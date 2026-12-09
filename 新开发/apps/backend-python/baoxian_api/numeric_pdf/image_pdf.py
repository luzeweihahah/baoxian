"""Wrap ordered page images in a PDF without recompressing their pixels lossily."""
from io import BytesIO

from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject, NumberObject


def image_pdf(images, dpi=180):
    writer = PdfWriter()
    for image in images:
        if image is None:
            writer.add_blank_page(width=72, height=72)
            continue
        width, height = (pixels * 72 / dpi for pixels in image.size)
        page = writer.add_blank_page(width=width, height=height)
        raster = DecodedStreamObject()
        raster.set_data(image.tobytes())
        raster.update({NameObject(key): value for key, value in {
            '/Type': NameObject('/XObject'), '/Subtype': NameObject('/Image'),
            '/Width': NumberObject(image.width), '/Height': NumberObject(image.height),
            '/ColorSpace': NameObject('/DeviceRGB'), '/BitsPerComponent': NumberObject(8),
        }.items()})
        page[NameObject('/Resources')] = DictionaryObject({
            NameObject('/XObject'): DictionaryObject({
                NameObject('/PageImage'): writer._add_object(raster.flate_encode()),
            }),
        })
        content = DecodedStreamObject()
        content.set_data(f'q {width:.10f} 0 0 {height:.10f} 0 0 cm /PageImage Do Q\n'.encode('ascii'))
        page.replace_contents(content)
    result = BytesIO()
    writer.write(result)
    return result.getvalue()
