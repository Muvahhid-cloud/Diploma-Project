"""The proof of concept of the riskiest assumption runs and holds (docs/pa2)."""

from evals.proof_of_concept import prove


def test_a_sentence_becomes_the_same_valid_house_twice() -> None:
    proof = prove("house", "Two-storey house of 160 m2 with 3 bedrooms, 2 bathrooms and a garage.")
    assert proof.outcome == "built"
    assert proof.valid and proof.same
    assert proof.elements > 50


def test_what_cannot_be_built_is_refused_not_guessed() -> None:
    proof = prove("tower", "A house with 9 storeys and 4 bedrooms.")
    assert proof.outcome != "built" and not proof.valid


def test_a_text_about_no_building_gets_a_question() -> None:
    assert prove("joke", "Tell me a joke about cats.").outcome == "asked a question"
