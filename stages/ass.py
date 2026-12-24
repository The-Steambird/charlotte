import re

lazy from pathlib import Path


# Nine cues of Cs_Natlan_AQ50113101_BSSU_Boy were somehow appended to the Vietnamese subtitle.
# They start after the MVBT video ends at 1:06.53.
VIDEO_END_FIXES = {"Cs_Natlan_AQ50120901_MVBT_VI": "00:01:06,53"}


def game_font(lang: str) -> tuple[str, str]:
    """The family name a language's lines ask for, and the game's file that carries it."""
    if lang == "JP":
        return "SDK_JP_Web", "ja-jp.ttf"
    return "SDK_SC_Web", "zh-cn.ttf"


class ASS:
    timing = re.compile(r"\d\d:\d\d:\d\d,\d\d")
    tags = r"{\blur1.2\xbord0.0666667}"
    html_tag_fix = (
        # <b> → {\b1},  <i> → {\i1},  <u> → {\u1}
        (re.compile(r"<([ubi])>"), r"{\\\g<1>1}"),
        # </b> → {\b0},  </i> → {\i0},  </u> → {\u0}
        (re.compile(r"</([ubi])>"), r"{\\\g<1>0}"),
        # <font color="#RRGGBB"> → {\c&HBBGGRR&} (ASS uses BGR order)
        (re.compile(r'<font\s+color="?#(\w{2})(\w{2})(\w{2})"?>'), r"{\\c&H\3\2\1&}"),
        # </font> → (removed)
        (re.compile(r"</font>"), ""),
    )

    def __init__(self, srt_file: Path, lang: str):
        self.srt_file = srt_file
        self.font, _ = game_font(lang)
        self.dialog_lines: list[str] = []

    def parse_srt(self) -> bool:
        # Some SRT files carry a BOM which breaks the digit check on the first block.
        content = self.srt_file.read_text(encoding="utf-8-sig")
        content = "\n".join(content.splitlines()).strip()
        video_end = VIDEO_END_FIXES.get(self.srt_file.stem)

        for block in re.split(r"\n{2,}", content):
            lines = block.split("\n")
            if len(lines) < 3 or not lines[0].strip().isdigit():
                continue

            timings = self.timing.findall(lines[1])
            if len(timings) != 2:
                continue
            if video_end is not None and timings[0] >= video_end:
                continue

            # HH:MM:SS,cc -> H:MM:SS.cc
            start, end = (t.replace(",", ".").removeprefix("0") for t in timings)

            # Renderers draw a soft break (\n) as a space unless WrapStyle is 2, which is why the
            # lines are joined with a hard break.
            text = "\\N".join(line for line in lines[2:] if line.strip())
            for pattern, repl in self.html_tag_fix:
                text = pattern.sub(repl, text)

            self.dialog_lines.append(f"Dialogue: 0,{start},{end},Default,,0,0,0,,{self.tags}{text}")

        return bool(self.dialog_lines)

    def convert_to_ass(self, folder: Path) -> Path:
        folder.mkdir(parents=True, exist_ok=True)
        output_file = folder / (self.srt_file.stem + ".ass")

        # Default style matching official GI subtitle style.
        style_line = ",".join(
            [
                "Style: Default",  # Name
                self.font,  # Font
                "10.9",  # Fontsize
                "&H00FFFFFF",  # PrimaryColour
                "&H000000FF",  # SecondaryColour
                "&H40303030",  # OutlineColour
                "&H00484848",  # BackColour
                "0",  # Bold
                "0",  # Italic
                "0",  # Underline
                "0",  # StrikeOut
                "100.0",  # ScaleX
                "100.0",  # ScaleY
                "0.0",  # Spacing
                "0.0",  # Angle
                "1",  # BorderStyle
                "0.05",  # Outline
                "0",  # Shadow
                "2",  # Alignment
                "13",  # MarginL
                "13",  # MarginR
                "17",  # MarginV
                "1",  # Encoding
            ]
        )

        header = (
            "[Script Info]\n"
            "; This is an Advanced Sub Station Alpha v4+ script.\n"
            "ScriptType: v4.00+\n"
            "Collisions: Normal\n"
            "WrapStyle: 1\n"
            "ScaledBorderAndShadow: yes\n"
            "PlayDepth: 0\n"
            "PlayResX: 512\n"
            "PlayResY: 288\n"
            "\n"
            "[V4+ Styles]\n"
            "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, "
            "OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, "
            "ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, "
            "MarginL, MarginR, MarginV, Encoding\n"
            f"{style_line}\n"
            "\n"
            "[Events]\n"
            "Format: Layer, Start, End, Style, Actor, MarginL, MarginR, MarginV, Effect, Text"
        )

        output_file.write_text("\n".join([header, *self.dialog_lines]), encoding="utf-8")
        return output_file
