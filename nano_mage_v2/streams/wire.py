"""Binary transport shared by the monitor and desktop chat."""

from io import BytesIO
from struct import Struct

from PIL import Image

HEADER = Struct("<Bd")
SCREEN = 1
MIC = 2


def unpack(packet):
    if len(packet) <= HEADER.size:
        raise ValueError("Invalid stream packet")
    channel, stamp = HEADER.unpack_from(packet)
    payload = packet[HEADER.size :]
    if channel == SCREEN:
        with Image.open(BytesIO(payload), formats=["JPEG"]) as img:
            if max(img.size) > 1024:
                raise ValueError("Screen frame is too large")
            return channel, stamp, img.convert("RGB")
    if channel == MIC:
        return channel, stamp, payload
    raise ValueError("Unexpected input channel")
