from payflow.fees import gateway_fee


def test_fee_is_two_percent_plus_fixed():
    assert gateway_fee(50_000) == 1_300
    assert gateway_fee(1) == 300
