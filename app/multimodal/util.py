import base64


def open_image_as_base64(filename):
    with open(filename, "rb") as image_file:
        image_data = image_file.read()
    image_base64 = base64.b64encode(image_data).decode("utf-8")
    imagetype = filename.split('.')[-1]
    return f"data:image/{imagetype};base64,{image_base64}"