from execution.summary_movement_labels import classify_group_movement


def test_group_labels_distinguish_direction_and_strength():
    assert classify_group_movement([0.3, 0.8, 1.2], threshold_attention=0.5, threshold_strong=1.1) == "ALTA"
    assert classify_group_movement([1.2, 1.8, 2.1], threshold_attention=0.5, threshold_strong=1.5) == "ALTA FORTE"
    assert classify_group_movement([-1.2, -1.8, -2.1], threshold_attention=0.5, threshold_strong=1.5) == "QUEDA FORTE"


def test_group_labels_respect_breadth_and_neutral_ranges():
    assert classify_group_movement([1.0, 0.8, -0.2, 0.1], threshold_attention=0.5, threshold_strong=1.5) == "MISTA"
    assert classify_group_movement([0.1, -0.2, 0.3], threshold_attention=0.5, threshold_strong=1.5) == "ESTÁVEL"
    assert classify_group_movement([None, float("nan")], threshold_attention=0.5, threshold_strong=1.5) == "SEM DADOS"
