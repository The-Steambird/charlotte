from pathlib import Path

import vapoursynth as vs


def upscale(clip: vs.VideoNode, height: int) -> vs.VideoNode:
    """The luma is doubled by ArtCNN and then scaled to the height. ArtCNN has no part for color,
    and Lanczos scales that on its own."""
    model = Path(__file__).parent / "ArtCNN_R8F64.onnx"
    width = clip.width * height // clip.height
    luma = clip.std.ShufflePlanes(0, vs.GRAY).resize.Point(format=vs.GRAYH)
    doubled = vs.core.ort.Model(luma, str(model), provider="DML", fp16=True, output_format=1)
    luma = doubled.resize.Lanczos(
        width, height, format=vs.GRAY10, range_s="limited", dither_type="error_diffusion"
    )
    color = clip.resize.Lanczos(width, height, format=vs.YUV420P10)
    return vs.core.std.ShufflePlanes([luma, color, color], [0, 1, 2], vs.YUV)
