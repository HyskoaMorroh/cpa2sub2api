import base64
import io
import json
import random
import unittest

from PIL import Image

import image_normalize
from official_cpa_runtime import IMAGE_PREFLIGHT_LIMIT, _image_limit_from_error, _preflight_inline_images


def sample_png(size, mode="RGB"):
    pixels = random.Random(7).randbytes(size * size * len(mode))
    image = Image.frombytes(mode, (size, size), pixels)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


class ImageNormalizeTests(unittest.TestCase):
    def test_all_inline_formats_fit_the_reported_limit(self):
        limit = 16384
        large = base64.b64encode(sample_png(128)).decode("ascii")
        remote = "https://images.example.invalid/sample.png"
        value = [
            {"image_url": {"url": "data:image/png;base64," + large}},
            {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": large}},
            {"inline_data": {"mime_type": "image/png", "data": large}},
            {"inlineData": {"mimeType": "image/png", "data": large}},
            {"image_url": remote},
        ]
        result, changed = image_normalize.normalize(value, limit)
        self.assertEqual(changed, 4)
        self.assertEqual(result[4]["image_url"], remote)
        data_url = result[0]["image_url"]["url"]
        self.assertTrue(data_url.startswith("data:image/jpeg;base64,"))
        encoded = [data_url.split(",", 1)[1]]
        for index, field, mime in ((1, "source", "media_type"), (2, "inline_data", "mime_type"), (3, "inlineData", "mimeType")):
            block = result[index][field]
            self.assertEqual(block[mime], "image/jpeg")
            encoded.append(block["data"])
        for data in encoded:
            raw = base64.b64decode(data)
            self.assertLessEqual(len(raw), limit)
            with Image.open(io.BytesIO(raw)) as image:
                self.assertEqual(image.format, "JPEG")
                image.load()

    def test_reported_limit_must_describe_the_image(self):
        self.assertIsNone(_image_limit_from_error(b'{"error":{"message":"Request body exceeds 16384 bytes"}}'))
        self.assertEqual(_image_limit_from_error(b"maximum image size of 16384 bytes"), 16384)
        self.assertEqual(_image_limit_from_error(b"Image must be smaller than 8192 bytes"), 8192)
        self.assertEqual(_image_limit_from_error(b"limit is 512 bytes per image"), 512)

    def test_an_encoding_still_over_the_cap_is_not_used(self):
        source = "data:image/png;base64," + base64.b64encode(sample_png(128, "RGBA")).decode("ascii")
        result, changed = image_normalize.normalize({"image_url": source}, 1024)
        self.assertEqual(changed, 0)
        self.assertEqual(result["image_url"], source)

    def test_preflight_shrinks_custom_tool_output_image_before_upstream_attempt(self):
        raw = sample_png(768)
        self.assertGreater(len(raw), IMAGE_PREFLIGHT_LIMIT)
        url = "data:image/png;base64," + base64.b64encode(raw).decode("ascii")
        body = {
            "model": "gpt-6.3-astra",
            "input": [
                {"type": "custom_tool_call_output", "call_id": "call_1", "output": [
                    {"type": "input_text", "text": "Script completed"},
                    {"type": "input_image", "image_url": url, "detail": "original"},
                ]},
            ],
        }
        normalized, changed = _preflight_inline_images(json.dumps(body).encode("utf-8"))
        self.assertEqual(changed, 1)
        value = json.loads(normalized)
        new_url = value["input"][0]["output"][1]["image_url"]
        self.assertNotEqual(new_url, url)
        new_raw = base64.b64decode(new_url.split(",", 1)[1])
        self.assertLessEqual(len(new_raw), IMAGE_PREFLIGHT_LIMIT)

    def test_preflight_leaves_a_small_or_invalid_body_byte_identical(self):
        small = json.dumps({"model": "gpt-6.3-astra", "input": [{"role": "user", "content": "hello"}]}).encode()
        self.assertEqual(_preflight_inline_images(small), (small, 0))
        self.assertEqual(_preflight_inline_images(b"not-json", 1048576), (b"not-json", 0))
