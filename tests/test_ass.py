import pytest

from stages.ass import ASS


BASIC_SRT = """1
00:00:01,234 --> 00:00:02,345
Hello
"""


def write_srt(tmp_path, text):
    srt = tmp_path / "Cs_Test_EN.srt"
    srt.write_text(text, encoding="utf-8")
    return srt


def parse(tmp_path, text, lang="EN") -> ASS:
    ass = ASS(write_srt(tmp_path, text), lang)
    assert ass.parse_srt()
    return ass


def shown_texts(ass: ASS) -> list[str]:
    """The text of every cue, leaving out the four outline copies."""
    return [line.split(",,")[-1] for line in ass.dialog_lines if ",Default," in line]


def convert_ass(tmp_path, text, lang="EN"):
    ass = parse(tmp_path, text, lang)
    return ass.convert_to_ass(tmp_path / "out").read_text(encoding="utf-8")


# --- SRT parsing ---


def test_timing_truncated_to_centiseconds(tmp_path):
    ass = parse(tmp_path, BASIC_SRT)
    assert ass.dialog_lines[-1] == "Dialogue: 4,0:00:01.23,0:00:02.34,Default,,64,64,53,,Hello"


def test_every_text_line_is_kept_and_joined_with_a_hard_break(tmp_path):
    """Cs_Fontaine_LQ1403901_Edg has blocks with three text lines. The join is \\N because
    libass and VSFilter render a soft \\n as a space under every WrapStyle but 2."""
    ass = parse(tmp_path, "1\n00:00:01,000 --> 00:00:02,000\nOne\nTwo\nThree\n")
    assert shown_texts(ass) == [r"One\NTwo\NThree"]


def test_spaces_around_a_line_are_kept(tmp_path):
    """The spaces become no-break spaces because renderers ignore normal ones when they center a
    line."""
    ass = parse(tmp_path, "1\n00:00:01,000 --> 00:00:02,000\n  One two\nThree \n")
    space = "{\\fscx75}\u00a0{\\fscx100}"
    assert shown_texts(ass) == [rf"{space}{space}One two\NThree{space}"]


def test_bom_first_block_parsed(tmp_path):
    """22 upstream files carry a BOM. It would otherwise glue onto the first index."""
    ass = parse(tmp_path, chr(0xFEFF) + BASIC_SRT)
    assert shown_texts(ass) == ["Hello"]


def test_malformed_blocks_skipped(tmp_path):
    srt = (
        "abc\n00:00:01,000 --> 00:00:02,000\nNo index\n"
        "\n"
        "2\nnot a timing line\nNo timing\n"
        "\n"
        "3\n00:00:03,000 --> 00:00:04,000\nValid\n\n"
        "4\n00:00:04,000 --> 00:00:05,000\n \n"
    )
    ass = parse(tmp_path, srt)
    assert shown_texts(ass) == ["Valid"]


@pytest.mark.parametrize("traveler, sibling", [("Boy", "вашу сестру"), ("Girl", "вашего брата")])
def test_gender_tags_follow_the_traveler(tmp_path, traveler, sibling):
    srt = tmp_path / f"OpeningSequence_{traveler}_RU.srt"
    text = "{M#вашу}{F#вашего} {M#сестру}{F#брата}"
    srt.write_text(f"1\n00:00:01,000 --> 00:00:02,000\n{text}\n", encoding="utf-8")
    ass = ASS(srt, "RU")
    assert ass.parse_srt()
    assert shown_texts(ass) == [sibling]


# --- ASS conversion ---


def test_outline_copies_have_their_own_layers_and_no_font_color(tmp_path):
    """The copies use separate layers because renderers don't let lines on the same layer overlap.
    The font color is removed from them because the outline is always gray in the game."""
    srt = '1\n00:00:01,000 --> 00:00:02,000\n<font color="#A1B2C3">Hello</font>\n'
    ass = parse(tmp_path, srt)
    assert ass.dialog_lines[:4] == [
        "Dialogue: 0,0:00:01.00,0:00:02.00,Outline,,65,63,54,,Hello",
        "Dialogue: 1,0:00:01.00,0:00:02.00,Outline,,65,63,52,,Hello",
        "Dialogue: 2,0:00:01.00,0:00:02.00,Outline,,63,65,54,,Hello",
        "Dialogue: 3,0:00:01.00,0:00:02.00,Outline,,63,65,52,,Hello",
    ]


@pytest.mark.parametrize("kind, before", [("S", "Eternally T"), ("D", "Eternally Tr")])
def test_ruby_is_drawn_above_a_lowered_line(tmp_path, kind, before):
    srt = f"1\n00:00:01,000 --> 00:00:02,000\nEternally Tr{{RUBY#[{kind}]Small}}anscendent\n"
    ass = parse(tmp_path, srt)
    line, small = [line for line in ass.dialog_lines if ",Default," in line]
    assert line.endswith(",64,64,38,,Eternally Transcendent")
    assert small.startswith("Dialogue: 9,")
    assert ",64,64,64,," in small
    hidden = r"{\r\alpha&HFF&}"
    assert small.endswith(rf",,{hidden}{before}{{\r\fs15.8}}Small{hidden}anscendent")


@pytest.mark.parametrize("lang, font", [("EN", "SDK_SC_Web"), ("JP", "SDK_JP_Web")])
def test_default_style_and_header(tmp_path, lang, font):
    content = convert_ass(tmp_path, BASIC_SRT, lang)
    assert "ScriptType: v4.00+" in content
    assert "PlayResX: 1600" in content
    assert "WrapStyle: 1" in content
    assert f"Style: Default,{font},33.97,&H00FFFFFF," in content
    assert f"Style: Outline,{font},33.97,&HCC333333," in content
    assert "[Events]" in content


def test_html_tags_converted_to_ass_overrides(tmp_path):
    srt = (
        "1\n00:00:01,000 --> 00:00:02,000\n"
        '<b>bold</b> <i>it</i> <u>ul</u> <font color="#A1B2C3">red</font>\n'
        "\n"
        "2\n00:00:03,000 --> 00:00:04,000\n"
        "<font color=#0D0E0F>unquoted</font>\n"
    )
    content = convert_ass(tmp_path, srt)
    assert r"{\b1}bold{\b0}" in content
    assert r"{\i1}it{\i0}" in content
    assert r"{\u1}ul{\u0}" in content
    assert r"{\c&HC3B2A1&}red" in content  # ASS colors are BGR
    assert r"{\c&H0F0E0D&}unquoted" in content
    assert "<" not in content.split("[Events]")[1]
