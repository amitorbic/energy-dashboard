-- 083: tdsp_contacts (082) was created with the server's default collation
-- (utf8mb4_general_ci); the tables it joins to (edi_867_usage) use
-- utf8mb4_unicode_ci, and MariaDB refuses to compare the two. Match them.
-- Needs 082 first.

ALTER TABLE tdsp_contacts CONVERT TO CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
