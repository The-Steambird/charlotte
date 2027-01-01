from pathlib import Path

from preview import compare, previewing, show
from vsdeband import deband_detail_mask, placebo_deband
from vsdenoise import deblock_qed
from vsjetpack import setup_logging
from vssource import BestSource
from vstools import core, finalize_clip, initialize_clip
lazy from vapoursynth import VideoNode


setup_logging()


def filter_chain(input_path: Path) -> VideoNode:
    # Only a preview saves the index. In a conversion it would end up in the working directory,
    # which can be the game's folder, and Charlotte might not have write permission there.
    cache = BestSource.CacheMode.ABSOLUTE if previewing() else BestSource.CacheMode.NEVER
    source = BestSource(cachemode=cache, show_pretty_progress=False)
    clip = initialize_clip(clip=source.source(input_path), bits=16)

    deblock = deblock_qed(clip, quant=(24, 0), alpha=(1, 1), beta=(2, 2), chroma_mode=0)

    detail_mask = (
        deband_detail_mask(clip=deblock, sigma=1.0, brz=(0.01, 0.015))
        .std.Maximum()
        .std.BoxBlur(hradius=1, vradius=1)
    )
    deband = placebo_deband(clip=deblock, radius=32, thr=2, grain=0, iterations=4)
    deband = placebo_deband(clip=deband, radius=64, thr=1.5, grain=0, iterations=4)

    merge = core.std.MaskedMerge(clipa=deband, clipb=clip, mask=detail_mask, planes=[0])

    final = finalize_clip(clip=merge, bits=10)

    # Shows the steps in vsview and does nothing in a conversion.
    show(clip, "Source")
    compare("Deblock", clip, deblock)
    show(detail_mask, "Detail Mask")
    compare("Deband", deblock, deband)
    show(merge, "Merge")
    show(final, "Filtered")

    return final


if __name__ in {"__main__", "__vapoursynth__", "__vsview__"}:
    stem = globals()["stem"]
    final = filter_chain(Path(__file__).parent.parent / "output" / stem / f"{stem}.ivf")

    if __name__ != "__vsview__":
        final.set_output()
