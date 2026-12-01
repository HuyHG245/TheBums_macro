from grid114.reward_preview import currency_gate
from grid114.session_rates import clean_values


def test_currency_gate_keeps_gem_stricter_than_gold():
    assert currency_gate("gold", .80, .80)
    assert currency_gate("gem", .84, .98)
    assert not currency_gate("gem", .70, .99)
    assert not currency_gate("gem", .84, .90)


def test_clean_values_accepts_confirmed_gem_and_perks_only():
    cleaned = clean_values({"gold": 5, "gem": 6, "mythic_perk": 1, "other": 9, "bad": -1})
    assert cleaned == {"gold": 5, "gem": 6, "mythic_perk": 1}
