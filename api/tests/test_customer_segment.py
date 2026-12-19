"""Customer segment from account name (utils/customer_segment.py)."""
import pytest

from utils.customer_segment import SEGMENTS, classify


@pytest.mark.parametrize("name,segment", [
    ("Omni Pharmacy", "medical"),
    ("Bright Smiles Dental PA", "medical"),
    ("Taqueria El Sol LLC", "restaurant_food"),
    ("Main St Grill", "restaurant_food"),
    ("Oak Villas Apartments", "apartments_property"),
    ("Tarantino Property", "apartments_property"),
    ("First Baptist Church", "church_nonprofit"),
    ("Malibu Tan Enterprise", "salon_spa_fitness"),
    ("Joe's Auto Repair", "auto"),
    ("Mechanical Masters", "industrial"),
    ("Sunrise Motel", "hospitality"),
    ("Little Stars Daycare", "school_daycare"),
    ("Corner Food Mart", "restaurant_food"),
    ("XYZ Inc", "office_professional"),
])
def test_business_names(name, segment):
    assert classify(name).segment == segment


def test_person_name_is_residential():
    assert classify("Timothy Tyler").segment == "residential"
    assert classify("Smith, John A").segment == "residential"


def test_person_name_matching_name_columns_is_confident():
    assert classify("Jane Doe", "Jane", "Doe").confidence > classify("Jane Doe").confidence


def test_name_columns_without_company_is_residential():
    seg = classify(None, "Jane", "Doe")
    assert seg.segment == "residential" and seg.confidence >= 0.9


def test_short_words_need_whole_word():
    # 'pet' must not match 'Peter', 'tan' must not match 'Tanya'
    assert classify("Peter Smith").segment == "residential"
    assert classify("Tanya Prichard").segment == "residential"


def test_unknown_and_blank():
    assert classify("Petco").segment == "other"
    assert classify("").confidence == 0.0
    assert classify("nan").segment == "other"
    assert classify(float("nan"), float("nan"), None).segment == "other"
    assert classify(12345).segment == "other"


def test_generic_business_word_loses_to_specific():
    assert classify("Smiles Dental Group LLC").segment == "medical"


def test_segments_listed():
    assert {"residential", "other", "restaurant_food"} <= set(SEGMENTS)
