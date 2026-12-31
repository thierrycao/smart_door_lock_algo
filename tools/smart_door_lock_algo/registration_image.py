"""Convert an upright offline image to the camera-oriented native wire frame."""
from PIL import Image, ImageOps

from .protocol import encode_rotation


def prepare_image(source, width, height, camera_orientation):
    encode_rotation(camera_orientation)
    if width <= 0 or height <= 0:
        raise ValueError('设备图像尺寸无效')
    upright_size = (height, width) if camera_orientation in (90, 270) else (width, height)
    image = ImageOps.fit(ImageOps.exif_transpose(source).convert('L'), upright_size)
    transforms = {90: Image.Transpose.ROTATE_270, 180: Image.Transpose.ROTATE_180,
                  270: Image.Transpose.ROTATE_90}
    if camera_orientation:
        image = image.transpose(transforms[camera_orientation])
    assert image.size == (width, height)
    return image.tobytes()
