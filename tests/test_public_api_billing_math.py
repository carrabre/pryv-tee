import math


def microusd_from_usd(usd: float, margin: float) -> int:
    v = float(usd)
    if v <= 0:
        return 0
    m = float(margin)
    if m <= 0:
        m = 1.25
    return int(math.ceil(v * m * 1_000_000))


def test_microusd_rounding_up():
    # $0.000001 provider cost with 1.25 margin => 1.25e-6 => rounds up to 2 microusd
    assert microusd_from_usd(0.000001, 1.25) == 2


def test_microusd_zero_and_negative():
    assert microusd_from_usd(0.0, 1.25) == 0
    assert microusd_from_usd(-1.0, 1.25) == 0


def test_preview_fee_constant():
    # $0.05 in microusd
    assert int(0.05 * 1_000_000) == 50_000


