import re

lazy from pathlib import Path

from resources.fonts import game_font


# Nine cues of Cs_Natlan_AQ50113101_BSSU_Boy were somehow appended to the Vietnamese subtitle.
# They start after the MVBT video ends at 1:06.53.
VIDEO_END_FIXES = {"Cs_Natlan_AQ50120901_MVBT_VI": "00:01:06,53"}


class ASS:
    timing = re.compile(r"\d\d:\d\d:\d\d,\d\d")
    gender_tag = re.compile(r"{M#([^}]*)}{F#([^}]*)}")
    ruby_tag = re.compile(r"(.*){RUBY#\[([SD])]([^}]*)}(.*)")
    color_tag = re.compile(r"{\\c&H\w+&}")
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
        self.lang = lang
        self.font, _ = game_font(lang)
        self.dialog_lines: list[str] = []

    def keep_spaces(self, line: str) -> str:
        """Replaces the spaces at the start and end of a line with no-break spaces so that subtitle
        renderers count them when they center the text, like the game does. In the game's fonts a
        no-break space is 0.4 em wide and a normal one is 0.3 em, so the no-break spaces are scaled
        to 75 %."""
        space = "{\\fscx75}\u00a0{\\fscx100}"
        leading = len(line) - len(line.lstrip(" "))
        trailing = len(line) - len(line.rstrip(" "))
        return space * leading + line.strip(" ") + space * trailing

    def add_cue(self, start: str, end: str, text: str, margin_v: int, layer: int = 0) -> None:
        """Adds a subtitle line and its outline. Like in the game, the outline consists of four gray
        copies of the line, each shifted diagonally by one unit. The copies use separate layers
        because renderers don't let lines on the same layer overlap."""
        outline = self.color_tag.sub("", text)
        for x, y in ((1, 1), (1, -1), (-1, 1), (-1, -1)):
            margins = f"{64 + x},{64 - x},{margin_v + y}"
            self.dialog_lines.append(
                f"Dialogue: {layer},{start},{end},Outline,,{margins},,{outline}"
            )
            layer += 1
        self.dialog_lines.append(
            f"Dialogue: {layer},{start},{end},Default,,64,64,{margin_v},,{text}"
        )

    def add_ruby_cue(self, start: str, end: str, ruby: re.Match) -> None:
        """Adds a subtitle line with small text above one of its words. The game moves these lines
        down by 15 units to make room for the small text, so the bottom margin is 38 instead of
        53."""
        before, kind, small, after = ruby.groups()
        self.add_cue(start, end, before + after, 38)

        # A D tag centers the small text right where the tag is. For an S tag, the character before
        # the tag is left out so that the small text is centered on that character instead.
        if kind == "S":
            before = before[:-1]

        # The rest of the line is added as invisible text to position the small text without
        # measuring any widths. The size of 15.8 is 13 in the game, converted the same way as the
        # font size in convert_to_ass.
        hidden = r"{\r\alpha&HFF&}"
        shown = r"{\r\fs15.8}"
        text = hidden + before + shown + small + hidden + after

        # The game places the small text above the tallest letter in the line. These heights were
        # measured for each language in recordings of the BCM cutscene and may be too high for a
        # line with shorter letters.
        heights = {"CHS": 27, "CHT": 27, "JP": 27, "FR": 30, "VI": 29, "TH": 35}
        height = heights.get(self.lang, 26)
        self.add_cue(start, end, text, 38 + height, layer=5)

    def parse_srt(self) -> bool:
        # Some SRT files carry a BOM which breaks the digit check on the first block.
        content = self.srt_file.read_text(encoding="utf-8-sig").strip("\n")
        video_end = VIDEO_END_FIXES.get(self.srt_file.stem)

        # Keeps the words that match the traveler in the video. The Russian opening has some words
        # in two versions, such as {M#сестру}{F#брата} for the male and the female traveler.
        wording = r"\2" if "_Girl_" in self.srt_file.stem else r"\1"
        content = self.gender_tag.sub(wording, content)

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

            text_lines = [self.keep_spaces(line) for line in lines[2:] if line.strip()]
            if not text_lines:
                continue

            # The lines are joined with a hard break because renderers draw a soft one (\n) as a
            # space unless WrapStyle is 2.
            text = "\\N".join(text_lines)
            for pattern, repl in self.html_tag_fix:
                text = pattern.sub(repl, text)

            ruby = self.ruby_tag.fullmatch(text)
            if ruby:
                self.add_ruby_cue(start, end, ruby)
            else:
                self.add_cue(start, end, text, 53)

        return bool(self.dialog_lines)

    def convert_to_ass(self, folder: Path) -> Path:
        folder.mkdir(parents=True, exist_ok=True)
        output_file = folder / (self.srt_file.stem + ".ass")

        # Values come from the game's video player, which draws on a 1600x900 canvas. Its font size
        # is 28. ASS applies the size to the font's ascent plus descent (916 + 301) instead of its
        # em size (1000), and the game seems to round its 67.2 px text down to 67 px at 1440p.
        #
        #   28 * (916 + 301) / 1000 * 67 / 67.2 = 33.97
        styles = []
        for name, color in (("Default", "&H00FFFFFF"), ("Outline", "&HCC333333")):
            fields = [
                f"Style: {name}",  # Name
                self.font,  # Font
                "33.97",  # Fontsize
                color,  # PrimaryColour
                "&H000000FF",  # SecondaryColour
                "&H00000000",  # OutlineColour
                "&H00000000",  # BackColour
                "0",  # Bold
                "0",  # Italic
                "0",  # Underline
                "0",  # StrikeOut
                "100.0",  # ScaleX
                "100.0",  # ScaleY
                "0.0",  # Spacing
                "0.0",  # Angle
                "1",  # BorderStyle
                "0",  # Outline
                "0",  # Shadow
                "2",  # Alignment
                "64",  # MarginL
                "64",  # MarginR
                "53",  # MarginV
                "1",  # Encoding
            ]
            styles.append(",".join(fields))
        style_lines = "\n".join(styles)

        header = (
            "[Script Info]\n"
            "; This is an Advanced Sub Station Alpha v4+ script.\n"
            "ScriptType: v4.00+\n"
            "Collisions: Normal\n"
            "WrapStyle: 1\n"
            "ScaledBorderAndShadow: yes\n"
            "PlayDepth: 0\n"
            "PlayResX: 1600\n"
            "PlayResY: 900\n"
            "\n"
            "[V4+ Styles]\n"
            "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, "
            "OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, "
            "ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, "
            "MarginL, MarginR, MarginV, Encoding\n"
            f"{style_lines}\n"
            "\n"
            "[Events]\n"
            "Format: Layer, Start, End, Style, Actor, MarginL, MarginR, MarginV, Effect, Text"
        )

        output_file.write_text("\n".join([header, *self.dialog_lines]), encoding="utf-8")
        return output_file
