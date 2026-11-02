from study_transcriber.names import safe_id


def test_safe_id():
    assert safe_id("a/b:c") == "a_b_c"
    assert safe_id("x" * 100) == "x" * 64


def test_safe_id_keeps_letters_digits_underscore_and_dash_only():
    assert safe_id("Az09_-") == "Az09_-"
    assert safe_id("é日 .\\%") == "______"  # one underscore per character, none of them a letter
