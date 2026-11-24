from app.services.naming import group_key, natural_sort_key


def test_natural_sort_orders_numerically_not_lexically():
    names = ["Scan_10.jpg", "Scan_2.jpg", "Scan_1.jpg"]
    assert sorted(names, key=natural_sort_key) == ["Scan_1.jpg", "Scan_2.jpg", "Scan_10.jpg"]


def test_group_key_prefix_rule_strips_extension_and_counter():
    assert group_key("journal03_0001.jpg", "prefix") == "journal03"
    assert group_key("journal03-0001.jpg", "prefix") == "journal03"
    assert group_key("journal03_0002.jpg", "prefix") == "journal03"


def test_group_key_prefix_rule_handles_no_trailing_counter():
    assert group_key("grandpa.jpg", "prefix") == "grandpa"


def test_group_key_subfolder_rule_passes_through():
    # Caller resolves the actual subfolder name before calling; this rule
    # just echoes whatever it's given.
    assert group_key("nb03", "subfolder") == "nb03"
