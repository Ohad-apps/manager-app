#!/usr/bin/env python3
"""Dry tests: attachment parsing/classification/prompt. No network/quota."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import attachments as att

body = """
## Request
build like this ![shot](https://github.com/user-attachments/assets/abc-123)
spec: https://github.com/user-attachments/files/999/spec.pdf
direct https://example.com/pic.png and https://example.com/page.html
dup https://example.com/pic.png
"""
urls = att.parse_attachment_urls(body)
assert urls == ["https://github.com/user-attachments/assets/abc-123",
                "https://github.com/user-attachments/files/999/spec.pdf",
                "https://example.com/pic.png"], urls
assert att.parse_attachment_urls("") == []
assert att.sniff_kind(b"%PDF-1.7 x") == "pdf"
assert att.sniff_kind(b"\x89PNG\r\n\x1a\nrest") == "image"
assert att.sniff_kind(b"\xff\xd8\xff\xe0") == "image"
assert att.sniff_kind(b"hello", "https://x/y.pdf") == "pdf"
assert att.sniff_kind(b"hello", "https://x/y.bin") == "unknown"
uri = att.image_data_uri(b"\xff\xd8\xff" + b"\x00" * 50)
assert uri.startswith("data:image/jpeg;base64,")
prompt = att.summary_prompt("[manager] app", ["[PDF u, 2 pages]\nhello"], 2)
assert "2 image(s), 1 PDF(s)" in prompt and "hello" in prompt
# collect with mocked download: one good image, one failure -> warning, no crash
orig = att.download
att.download = lambda u: (_ for _ in ()).throw(ValueError("boom")) \
    if "bad" in u else b"\x89PNG\r\n\x1a\n" + b"\x00" * 20
images, texts, warnings = att.collect(
    "https://github.com/user-attachments/assets/ok "
    "https://github.com/user-attachments/assets/bad")
att.download = orig
assert len(images) == 1 and texts == [] and len(warnings) == 1, (images, warnings)
print("attachment tests OK")
