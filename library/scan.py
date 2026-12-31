"""Read ISBN barcodes from a photo. Photos are never written to disk."""
import io

import zxingcpp
from PIL import Image, ImageOps, UnidentifiedImageError
from pillow_heif import register_heif_opener

from . import isbn

register_heif_opener()
MAX_PIXELS = 60_000_000


class BadImage(ValueError):
    pass


def read_isbns(data):
    try:
        image = Image.open(io.BytesIO(data))
        if image.width * image.height > MAX_PIXELS:
            raise BadImage("too many pixels")
        image = ImageOps.exif_transpose(image).convert("L")
    except BadImage:
        raise
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError, Image.DecompressionBombError) as error:
        raise BadImage(str(error)) from error
    # A smaller copy suppresses sensor noise, the full size keeps thin bars, and contrast helps glare.
    small = image.copy()
    small.thumbnail((1600, 1600))
    for candidate in (small, image, ImageOps.autocontrast(small, cutoff=5)):
        found = []
        for code in zxingcpp.read_barcodes(candidate):
            value = isbn.normalize(code.text)
            if value and value not in found:
                found.append(value)
        if found:
            return found
    return []
