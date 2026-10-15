import pytest

from backend.workers.telegram_markdown import code_table


def test_code_table_calculates_widths_and_caps_column_gaps_at_two_spaces():
    rendered = code_table(
        (("Name", "left"), ("Value", "right"), ("Side", "left")),
        (("A", "1", "BUY"), ("LONG", "100", "SELL")),
    )

    lines = rendered.removeprefix("```\n").removesuffix("\n```").splitlines()
    assert lines == [
        "Name  Value  Side",
        "A  1  BUY",
        "LONG  100  SELL",
    ]
    assert all("   " not in line for line in lines)


def test_code_table_caps_uniform_column_padding_at_two_spaces():
    rendered = code_table((("Left", "left"), ("Right", "right")), (("AA", "10"), ("BB", "20")))
    lines = rendered.removeprefix("```\n").removesuffix("\n```").splitlines()

    assert lines[0] == "Left  Right"
    assert lines[1] == "AA  10"
    assert lines[2] == "BB  20"


def test_code_table_rejects_invalid_shapes_and_justification():
    with pytest.raises(ValueError, match="left or right"):
        code_table((("Value", "center"),), (("one",),))
    with pytest.raises(ValueError, match="column count"):
        code_table((("Value", "left"),), (("one", "two"),))
