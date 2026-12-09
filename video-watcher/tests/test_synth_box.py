import synth


def test_box_list_moves_both_ways():
    box = [(2.0, 2.6, "ltr"), (2.6, 3.2, "rtl")]
    f = lambda t: synth._box_frac(t, box)
    assert f(2.3) > f(2.0)
    assert f(2.9) < f(2.6)
    assert f(2.0) == 0.0 and f(1.0) == 0.0 and f(4.0) == 0.0
    assert abs(f(2.6) - 1.0) < 1e-9


def test_box_single_tuple_unchanged():
    assert synth._box_frac(1.5, (1.0, 2.0)) == 0.5
    assert synth._box_frac(2.5, (1.0, 2.0)) == 0.0
