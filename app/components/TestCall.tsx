import { useCallback, useEffect, useRef, useState } from "react";
import TeachRule from "./TeachRule";
import { Loader2, Mic, PhoneOff, Volume2 } from "lucide-react";
import api from "../utils/api";
import { apiErrorMessage } from "../utils/apiError";

// A test call with the collections agent, in the browser: you play the
// customer, by voice or by typing. No phone is dialed; DEMO accounts only.

interface Line {
  who: "agent" | "customer";
  text: string;
}
interface Result {
  outcome: string;
  summary: string;
  recorded?: boolean;
  next?: { step_label?: string; due_on?: string | null } | null;
}
interface Answer {
  id: number;
  heard?: string;
  reply: string | null;
  ended: boolean;
  voice?: "PREMIUM" | "STANDARD";
  language?: string;
  in_contact_hours?: boolean;
  result?: Result | null;
}
type Voice = "practice" | "cartesia" | "cartesia-us" | "off";
type Phase = "ready" | "thinking" | "speaking" | "listening" | "waiting" | "ended";

export const OUTCOME: Record<string, string> = {
  PROMISED: "Promised to pay",
  TALKED: "Talked, no date agreed",
  HANDOFF: "Handed to a person",
  WRONG_NUMBER: "Wrong number",
  NOT_REACHED: "Customer not reached",
};

export function Transcript({ lines }: { lines: Line[] }) {
  return (
    <ul className="space-y-1.5 text-xs">
      {lines.map((l, i) => (
        <li key={i} style={{ color: "var(--ct-text-primary)" }}>
          <b style={{ color: l.who === "agent" ? "var(--ct-text-secondary)" : "var(--amber-light)" }}>
            {l.who === "agent" ? "Agent" : "Customer"}:
          </b>{" "}
          {l.text}
        </li>
      ))}
    </ul>
  );
}

const SPEECH = 0.03; // loudness (0-1) that counts as speaking
const QUIET = 0.02;
// background noise raises both: speech must be this many times louder than the room, and the room counts as quiet
const OVER_ROOM = 2.5;
const ROOM_QUIET = 1.6;
const READ_MS = 150; // a pause this long: start reading what was said, while still listening
const PAUSE_MS = 900; // a pause this long ends the turn. Shorter cuts people off in the middle of a sentence
const MAX_MS = 30_000;
const RATE = 24000; // the voice arrives as raw 16-bit samples at this rate

const FILL_MS = 150; // no answer this soon: say "Okay." meanwhile

const getSpeech = (callId: number, practice: boolean, filler = "", signal?: AbortSignal) =>
  fetch(`/api/collections/agent/calls/${callId}/speech?practice=${practice}${filler}`, {
    headers: { Authorization: `Bearer ${localStorage.getItem("ap_token") ?? ""}` },
    signal,
  });

/** "Okay.", "Alright." and "Right." (cc.FILLERS) in the language of the call, ready to play. A missing one only means a silent wait. */
async function loadFillers(ctx: AudioContext, callId: number, practice: boolean): Promise<(AudioBuffer | null)[]> {
  const all: (AudioBuffer | null)[] = [];
  // one after the other: the voice service refuses several at once
  for (const i of [0, 1, 2]) {
    let sound: AudioBuffer | null = null;
    try {
      const r = await getSpeech(callId, practice, `&filler=${i}`);
      const bytes = await r.arrayBuffer();
      if (r.ok && bytes.byteLength > 1) {
        const view = new DataView(bytes);
        sound = ctx.createBuffer(1, bytes.byteLength >> 1, RATE);
        const out = sound.getChannelData(0);
        for (let k = 0; k < out.length; k++) out[k] = view.getInt16(k * 2, true) / 32768;
      }
    } catch {
      // stays null
    }
    all.push(sound);
  }
  return all;
}

/** Plays the agent's last words while they are still arriving, not before `from`. Resolves when the last sound has played. */
async function speak(ctx: AudioContext, callId: number, practice: boolean, signal: AbortSignal, from: number): Promise<void> {
  const r = await getSpeech(callId, practice, "", signal);
  if (!r.ok || !r.body) throw new Error((await r.json().catch(() => null))?.detail || "The voice service did not answer.");
  const reader = r.body.getReader();
  let at = from; // when the next piece starts
  let odd = new Uint8Array(0); // half a sample left over from the last piece
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    if (signal.aborted) return;
    const bytes = new Uint8Array(odd.length + value.length);
    bytes.set(odd);
    bytes.set(value, odd.length);
    const n = bytes.length >> 1;
    odd = bytes.slice(n * 2);
    if (!n) continue;
    const view = new DataView(bytes.buffer);
    const sound = ctx.createBuffer(1, n, RATE);
    const out = sound.getChannelData(0);
    for (let i = 0; i < n; i++) out[i] = view.getInt16(i * 2, true) / 32768;
    const src = ctx.createBufferSource();
    src.buffer = sound;
    src.connect(ctx.destination);
    at = Math.max(at, ctx.currentTime + 0.05);
    src.start(at);
    at += sound.duration;
  }
  await new Promise((ok) => setTimeout(ok, Math.max(0, (at - ctx.currentTime) * 1000)));
}

// hands the microphone's samples to the page
const TAP = `registerProcessor("tap", class extends AudioWorkletProcessor {
  process(i) { if (i[0][0]) this.port.postMessage(i[0][0].slice()); return true; }
});`;
const LEAD_S = 0.4; // kept from before the first word; more silence makes speech-to-text invent words

/** The recording so far as a WAV file. Unlike MediaRecorder's format it can be read before the recording ends. */
function wav(parts: Float32Array[], rate: number): Blob {
  const every = Math.max(1, Math.round(rate / 24000)); // 24 kHz is enough for speech
  const all = new Float32Array(parts.reduce((n, p) => n + p.length, 0));
  let o = 0;
  for (const p of parts) {
    all.set(p, o);
    o += p.length;
  }
  const n = Math.floor(all.length / every);
  const v = new DataView(new ArrayBuffer(44 + n * 2));
  const put = (at: number, t: string) => [...t].forEach((c, i) => v.setUint8(at + i, c.charCodeAt(0)));
  const hz = Math.round(rate / every);
  put(0, "RIFF");
  v.setUint32(4, 36 + n * 2, true);
  put(8, "WAVEfmt ");
  v.setUint32(16, 16, true);
  v.setUint16(20, 1, true);
  v.setUint16(22, 1, true);
  v.setUint32(24, hz, true);
  v.setUint32(28, hz * 2, true);
  v.setUint16(32, 2, true);
  v.setUint16(34, 16, true);
  put(36, "data");
  v.setUint32(40, n * 2, true);
  for (let i = 0; i < n; i++) {
    let sum = 0;
    for (let k = 0; k < every; k++) sum += all[i * every + k];
    v.setInt16(44 + i * 2, Math.max(-1, Math.min(1, sum / every)) * 32767, true);
  }
  return new Blob([v.buffer], { type: "audio/wav" });
}

const btn = "px-3 py-1 rounded-[var(--r-md)] border text-xs font-medium disabled:opacity-50 inline-flex items-center gap-1.5";
const btnStyle = { borderColor: "var(--ct-border-default)", color: "var(--ct-text-secondary)" };
const mainStyle = { background: "var(--ct-text-primary)", color: "var(--ct-surface)", borderColor: "var(--ct-text-primary)" };

/** practiceOnly: the account is not due for a call, so nothing may be recorded on it. */
export default function TestCall({ accountId, practiceOnly = false, onEnded }: {
  accountId: number;
  practiceOnly?: boolean;
  onEnded: () => void;
}) {
  const [phase, setPhase] = useState<Phase>("ready");
  const [lines, setLines] = useState<Line[]>([]);
  const [useMic, setUseMic] = useState(true);
  const [record, setRecord] = useState(!practiceOnly);
  const [typed, setTyped] = useState("");
  const [voice, setVoice] = useState<Voice>("practice"); // a premium voice only when chosen: its credits are limited
  const [noKey, setNoKey] = useState(false);
  const [offHours, setOffHours] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const [result, setResult] = useState<Result | null>(null);

  const call = useRef<number | null>(null); // the open call
  const alive = useRef(true);
  const mic = useRef(true);
  const player = useRef<AudioContext | null>(null);
  const speaking = useRef<AbortController | null>(null);
  const language = useRef("en");
  const fillers = useRef<(AudioBuffer | null)[]>([]);
  const filled = useRef(0); // how many were said on this call
  const busyUntil = useRef(0); // player time at which the last one ends
  const stream = useRef<MediaStream | null>(null);
  const stopTurn = useRef<(() => void) | null>(null); // drops the current recording
  const listenRef = useRef<() => void>(() => {});

  const silence = useCallback(() => {
    stopTurn.current?.();
    speaking.current?.abort();
    player.current?.close().catch(() => {});
    player.current = null;
    stream.current?.getTracks().forEach((t) => t.stop());
    stream.current = null;
  }, []);

  const finish = useCallback(
    (r: Result | null | undefined) => {
      call.current = null;
      setResult(r ?? null);
      setPhase("ended");
      onEnded();
    },
    [onEnded],
  );

  const yourTurn = useCallback(() => {
    if (!alive.current || !call.current) return;
    if (mic.current) listenRef.current();
    else setPhase("waiting");
  }, []);

  const play = useCallback(
    async (a: Answer) => {
      if (a.voice) setNoKey(a.voice === "STANDARD");
      if (a.reply) setLines((l) => [...l, { who: "agent", text: a.reply as string }]);
      const after = () => {
        if (!alive.current) return;
        if (a.ended) silence();
        else yourTurn();
      };
      // the result shows at once; the goodbye keeps playing
      if (a.ended) finish(a.result);
      const ctx = player.current;
      if (!a.reply || !ctx) return after();
      const practice = voice === "practice";
      if (!a.ended && a.language && a.language !== language.current) {
        language.current = a.language;
        fillers.current = [];
        loadFillers(ctx, a.id, practice).then((s) => {
          if (player.current === ctx) fillers.current = s;
        });
      }
      if (!a.ended) setPhase("speaking");
      const stop = new AbortController();
      speaking.current = stop;
      try {
        if (ctx.state !== "running") throw new Error("the browser blocked the sound.");
        await speak(ctx, a.id, practice, stop.signal, busyUntil.current);
      } catch (e) {
        if (alive.current && !stop.signal.aborted) setProblem(`No voice, text only: ${e instanceof Error ? e.message : "unknown error"}`);
      }
      if (!stop.signal.aborted) after();
    },
    [finish, silence, voice, yourTurn],
  );

  /** A short word at once, so the customer does not wait in silence. */
  const fill = useCallback((words: string) => {
    const ctx = player.current;
    const sound = fillers.current[words.includes("?") ? 2 : filled.current % 2];
    if (!ctx || ctx.state !== "running" || !sound) return;
    filled.current++;
    const src = ctx.createBufferSource();
    src.buffer = sound;
    src.connect(ctx.destination);
    src.start();
    busyUntil.current = ctx.currentTime + sound.duration;
  }, []);

  const send = useCallback(
    async (words: string) => {
      const id = call.current;
      if (!id) return;
      setPhase("thinking");
      setProblem(null);
      const form = new FormData();
      form.append("words", words);
      const wait = setTimeout(() => {
        if (alive.current && call.current === id) fill(words);
      }, FILL_MS);
      try {
        const r = await api.post<Answer>(`/collections/agent/calls/${id}/turn`, form, {
          headers: { "Content-Type": "multipart/form-data" },
        });
        clearTimeout(wait);
        if (!alive.current || call.current !== id) return; // hung up meanwhile
        if (!r.data.heard) {
          setProblem("Nothing was heard. Say it again.");
          return yourTurn();
        }
        const heard = r.data.heard;
        setLines((l) => [...l, { who: "customer", text: heard }]);
        await play(r.data);
      } catch (e) {
        clearTimeout(wait);
        if (!alive.current || call.current !== id) return;
        setProblem(apiErrorMessage(e, "The call was interrupted. Say it again."));
        setTyped(words);
        // no new recording by itself after an error: that could repeat forever
        setPhase("waiting");
      }
    },
    [fill, play, yourTurn],
  );

  const listen = useCallback(async () => {
    const id = call.current;
    try {
      if (!stream.current) {
        const s = await navigator.mediaDevices.getUserMedia({
          audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 },
        });
        if (!alive.current || call.current !== id || !mic.current) return s.getTracks().forEach((t) => t.stop());
        stream.current = s;
      }
    } catch {
      if (!alive.current || call.current !== id) return;
      mic.current = false;
      setUseMic(false);
      setProblem("No microphone, or it is not allowed for this site. You can type instead.");
      return setPhase("waiting");
    }
    const ctx = new AudioContext();
    const code = URL.createObjectURL(new Blob([TAP], { type: "text/javascript" }));
    try {
      await ctx.audioWorklet.addModule(code);
    } catch {
      ctx.close().catch(() => {});
      setProblem("This browser cannot record. You can type instead.");
      return setPhase("waiting");
    } finally {
      URL.revokeObjectURL(code);
    }
    // hung up, or switched to typing, meanwhile
    if (!alive.current || call.current !== id || !mic.current || !stream.current) return void ctx.close().catch(() => {});
    const meter = ctx.createAnalyser();
    meter.fftSize = 512;
    const tap = new AudioWorkletNode(ctx, "tap", { numberOfOutputs: 0 });
    const source = ctx.createMediaStreamSource(stream.current);
    source.connect(meter);
    source.connect(tap);
    let parts: Float32Array[] = [];
    let kept = 0; // samples in parts
    const data = new Uint8Array(meter.fftSize);
    const began = Date.now();
    let spoke = false;
    let quietSince = 0;
    let reading: AbortController | null = null; // the words are being read; speaking on drops it
    let words: string | null = null; // what was read

    const stop = () => {
      clearInterval(timer);
      reading?.abort();
      stopTurn.current = null;
      tap.port.onmessage = null;
      ctx.close().catch(() => {});
    };
    const read = async () => {
      const mine = reading;
      const form = new FormData();
      form.append("audio", wav(parts, ctx.sampleRate), "turn.wav");
      try {
        const r = await api.post<{ words: string }>(`/collections/agent/calls/${id}/hear`, form, {
          headers: { "Content-Type": "multipart/form-data" },
          signal: mine?.signal,
        });
        if (reading === mine) words = r.data.words;
      } catch (e) {
        if (reading !== mine || mine?.signal.aborted) return;
        stop();
        setProblem(apiErrorMessage(e, "The speech could not be read. Say it again."));
        setPhase("waiting");
      }
    };
    tap.port.onmessage = (e: MessageEvent<Float32Array>) => {
      parts.push(e.data);
      kept += e.data.length;
      while (!spoke && kept - parts[0].length > LEAD_S * ctx.sampleRate) {
        kept -= parts[0].length;
        parts = parts.slice(1);
      }
    };
    let room = 0; // starts as silence and rises with the background
    const timer = setInterval(() => {
      meter.getByteTimeDomainData(data);
      let sum = 0;
      for (const b of data) sum += ((b - 128) / 128) ** 2;
      const loud = Math.sqrt(sum / data.length);
      // the room's own level, learned while nobody speaks: a TV or a fan must not keep the turn open
      if (loud < Math.max(SPEECH, room * OVER_ROOM)) room = room * 0.97 + loud * 0.03;
      const speechAt = Math.max(SPEECH, room * OVER_ROOM);
      const quietAt = Math.max(QUIET, room * ROOM_QUIET);
      const over = Date.now() - began > MAX_MS;
      if (loud > speechAt && !(over && reading)) {
        // speaking, or going on after a short pause: read it all again at the next one
        spoke = true;
        quietSince = 0;
        words = null;
        reading?.abort();
        reading = null;
      } else if (loud < quietAt && spoke && !quietSince) quietSince = Date.now();
      const quiet = quietSince ? Date.now() - quietSince : 0;

      if (over && !spoke) {
        stop();
        return yourTurn(); // half a minute of silence: keep listening
      }
      if (spoke && !reading && (over || quiet > READ_MS)) {
        reading = new AbortController();
        read();
      }
      if (words !== null && (over || quiet > PAUSE_MS)) {
        const said = words;
        stop();
        if (said) return void send(said);
        setProblem("Nothing was heard. Say it again.");
        yourTurn();
      }
    }, 50);
    stopTurn.current = stop;
    setPhase("listening");
  }, [send, yourTurn]);
  useEffect(() => {
    listenRef.current = listen;
  }, [listen]);

  const start = async () => {
    // opened inside the click, so the browser lets the replies play
    if (voice !== "off") {
      player.current = new AudioContext({ sampleRate: RATE });
      player.current.resume().catch(() => {});
    }
    setPhase("thinking");
    setProblem(null);
    setLines([]);
    setResult(null);
    try {
      const r = await api.post<Answer>(`/collections/agent/accounts/${accountId}/call`, { record_result: record, agent: voice === "cartesia-us" ? "iris" : "siya" });
      if (!alive.current) return void api.post(`/collections/agent/calls/${r.data.id}/end`).catch(() => {});
      call.current = r.data.id;
      fillers.current = [];
      filled.current = busyUntil.current = 0;
      language.current = ""; // the first reply loads them
      setOffHours(r.data.in_contact_hours === false);
      await play(r.data);
    } catch (e) {
      if (!alive.current) return;
      setProblem(apiErrorMessage(e, "The call could not start"));
      setPhase("ready");
    }
  };

  const hangUp = async () => {
    const id = call.current;
    if (!id) return;
    call.current = null;
    silence();
    setPhase("thinking");
    try {
      const r = await api.post(`/collections/agent/calls/${id}/end`);
      if (alive.current) finish(r.data.result);
    } catch (e) {
      if (!alive.current) return;
      call.current = id;
      setProblem(apiErrorMessage(e, "Could not hang up. Try again."));
      setPhase("waiting");
    }
  };

  const changeMic = (on: boolean) => {
    mic.current = on;
    setUseMic(on);
    if (!on && phase === "listening") {
      stopTurn.current?.();
      setPhase("waiting");
    }
    if (on && phase === "waiting") listen();
  };

  // leaving the page or closing the panel hangs up
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
      silence();
      if (call.current) api.post(`/collections/agent/calls/${call.current}/end`).catch(() => {});
      call.current = null;
    };
  }, [silence]);

  const inCall = phase !== "ready" && phase !== "ended";
  const canTalk = phase === "listening" || phase === "waiting";

  return (
    <div className="rounded-[var(--r-lg)] border px-4 py-3 text-xs space-y-3" style={{ borderColor: "var(--ct-border-default)", color: "var(--ct-text-primary)" }}>
      <p style={{ color: "var(--ct-text-muted)" }}>
        <b style={{ color: "var(--ct-text-primary)" }}>Test call.</b> You play the customer; no phone is dialed. What you
        say goes to an outside AI service{voice.startsWith("cartesia") ? " and the reply to an outside voice service" : ""}, so use made-up details only. She
        speaks English and Spanish.
        {voice.startsWith("cartesia") && noKey && " No premium voice is set up on the server, so the practice voice speaks."}
      </p>

      {offHours && inCall && (
        <p style={{ color: "var(--amber-light)" }}>It is outside contact hours for this customer: a real call would not be made now.</p>
      )}

      {lines.length > 0 && <Transcript lines={lines} />}
      {problem && <p role="alert" style={{ color: "var(--danger-light)" }}>{problem}</p>}

      {inCall && (
        <>
          <p className="flex items-center gap-1.5" aria-live="polite" style={{ color: "var(--ct-text-muted)" }}>
            {phase === "thinking" && <><Loader2 size={12} className="animate-spin" /> One moment…</>}
            {phase === "speaking" && <><Volume2 size={12} /> The agent is speaking</>}
            {phase === "listening" && <><Mic size={12} style={{ color: "var(--danger-light)" }} /> Listening. Speak, then pause</>}
            {phase === "waiting" && "Your turn: type what the customer says"}
          </p>
          <form
            className="flex flex-wrap items-center gap-2"
            onSubmit={(e) => {
              e.preventDefault();
              const words = typed.trim();
              if (!words || !canTalk) return;
              stopTurn.current?.();
              setTyped("");
              send(words);
            }}
          >
            <input
              value={typed}
              onChange={(e) => setTyped(e.target.value)}
              placeholder="Or type what the customer says"
              aria-label="What the customer says"
              className="rounded-[var(--r-md)] border px-2 py-1 flex-1 min-w-[14rem]"
              style={{ borderColor: "var(--ct-border-default)", background: "var(--ct-surface)" }}
            />
            <button type="submit" disabled={!canTalk || !typed.trim()} className={btn} style={btnStyle}>Say it</button>
            <button type="button" onClick={() => changeMic(!useMic)} className={btn} style={btnStyle}>
              <Mic size={12} /> {useMic ? "Turn mic off" : "Use mic"}
            </button>
            <button type="button" onClick={hangUp} className={btn} style={{ borderColor: "var(--danger-light)", color: "var(--danger-light)" }}>
              <PhoneOff size={12} /> Hang up
            </button>
          </form>
        </>
      )}

      {phase === "ended" && result && (
        <div>
          <p><b>{OUTCOME[result.outcome] ?? result.outcome}.</b> {result.summary}</p>
          <p className="mt-0.5" style={{ color: "var(--ct-text-muted)" }}>
            {result.recorded === false
              ? "Practice only: nothing was recorded on the account."
              : result.next?.step_label
                ? `Recorded on the account. Next step: ${result.next.step_label}${result.next.due_on ? `, due ${result.next.due_on}` : ""}.`
                : "Recorded on the account."}
          </p>
          <TeachRule />
        </div>
      )}

      {!inCall && phase === "ready" && (
        <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
          <button onClick={start} className={btn} style={mainStyle}>Start the call</button>
          <label className="flex items-center gap-1.5">
            Voice
            <select
              value={voice}
              onChange={(e) => setVoice(e.target.value as Voice)}
              className="rounded-[var(--r-md)] border px-2 py-1"
              style={{ borderColor: "var(--ct-border-default)", background: "var(--ct-surface)" }}
            >
              <option value="practice">Practice voice (free)</option>
              <option value="cartesia">Female voice 1, Indian English (uses voice credits)</option>
              <option value="cartesia-us">Female voice 2, American (uses voice credits)</option>
              <option value="off">Off, text only</option>
            </select>
          </label>
          <label className="flex items-center gap-1.5">
            <input type="checkbox" checked={useMic} onChange={(e) => changeMic(e.target.checked)} /> Use the microphone
          </label>
          {practiceOnly ? (
            <span style={{ color: "var(--ct-text-muted)" }}>Practice only: nothing is recorded on the account.</span>
          ) : (
            <label className="flex items-center gap-1.5">
              <input type="checkbox" checked={record} onChange={(e) => setRecord(e.target.checked)} /> Record the result on the account
            </label>
          )}
        </div>
      )}
    </div>
  );
}
