import pytest

from backend.workers.telegram_markdown import code_table


def test_code_table_calculates_widths_and_preserves_alignment_padding():
    rendered = code_table(
        (("Name", "left"), ("Value", "right"), ("Side", "left")),
        (("A", "1", "BUY"), ("LONG", "100", "SELL")),
    )

    lines = rendered.removeprefix("```\n").removesuffix("\n```").splitlines()
    assert lines == [
        "Name  Value  Side",
        "A         1  BUY ",
        "LONG    100  SELL",
    ]
    assert len({len(line) for line in lines}) == 1


def test_code_table_uses_only_the_separator_beyond_alignment_padding():
    rendered = code_table((("Left", "left"), ("Right", "right")), (("AA", "10"), ("BB", "20")))
    lines = rendered.removeprefix("```\n").removesuffix("\n```").splitlines()

    assert lines[0] == "Left  Right"
    assert lines[1] == "AA       10"
    assert lines[2] == "BB       20"


def test_code_table_does_not_add_spacing_before_first_column_values():
    rendered = code_table((("ΔOI", "right"), ("Current OI", "right")), (("+7,094", "23,238"), ("-2,550", "21,820")))
    lines = rendered.removeprefix("```\n").removesuffix("\n```").splitlines()

    assert lines == ["   ΔOI  Current OI", "+7,094      23,238", "-2,550      21,820"]


def test_code_table_matches_top_movers_layout():
    rendered = code_table(
        (("ΔOI", "right"), ("Current OI", "right"), ("Type", "left"), ("Contract", "left"),
         ("Mid", "right"), ("Est. Notional", "right")),
        (
            ("+7,094", "23,238", "CALL", "GME $40 Call expiring 01/15/2027", "$1.26", "+$890,297.00"),
            ("+3,089", "12,917", "CALL", "GME $28 Call expiring 10/30/2026", "$1.84", "+$568,376.00"),
            ("-2,550", "21,820", "CALL", "GME $25 Call expiring 10/16/2026", "$2.99", "-$762,450.00"),
        ),
    )
    lines = rendered.removeprefix("```\n").removesuffix("\n```").splitlines()

    assert lines == [
        "   ΔOI  Current OI  Type  Contract                            Mid  Est. Notional",
        "+7,094      23,238  CALL  GME $40 Call expiring 01/15/2027  $1.26   +$890,297.00",
        "+3,089      12,917  CALL  GME $28 Call expiring 10/30/2026  $1.84   +$568,376.00",
        "-2,550      21,820  CALL  GME $25 Call expiring 10/16/2026  $2.99   -$762,450.00",
    ]


def test_code_table_rejects_invalid_shapes_and_justification():
    with pytest.raises(ValueError, match="left or right"):
        code_table((("Value", "center"),), (("one",),))
    with pytest.raises(ValueError, match="column count"):
        code_table((("Value", "left"),), (("one", "two"),))
