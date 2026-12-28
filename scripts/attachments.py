#!/usr/bin/env python3
"""Vision intake: real PDF/image reading, not name-only.

Ohad attaches files in the GitHub issue step (a prefilled issue URL cannot
carry files). We parse attachment URLs from the issue body, download them,
extract PDF text, downscale images, and summarize everything with the
vision model into the spec. Per-file failures are recorded and warned
about, never silent; the build then continues with the prompt only.
"""
import base64, io, re, urllib.request

MAX_FILES = 8
MAX_BYTES = 15 * 1024 * 1024
MAX_PDF_CHARS = 12000
MAX_PDF_PAGES = 30
IMG_EXT = (".png", ".jpg", ".jpeg", ".webp", ".gif")

URL_RE = re.compile(r"https?://[^\s)>\]\"']+")


def parse_attachment_urls(body):
    """GitHub user-attachments + direct pdf/image links, deduped, capped."""
    urls = []
    for raw in URL_RE.findall(body or ""):
        url = raw.rstrip(".,;")
        low = url.lower()
        is_gh_attach = "github.com/user-attachments/" in low
        is_file = low.split("?")[0].endswith(IMG_EXT + (".pdf", ".txt", ".md"))
        if (is_gh_attach or is_file) and url not in urls:
            urls.append(url)
    return urls[:MAX_FILES]


def sniff_kind(data, url=""):
    if data[:4] == b"%PDF":
        return "pdf"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image"
    if data[:3] == b"\xff\xd8\xff":
        return "image"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image"
    low = url.lower().split("?")[0]
    if low.endswith(".pdf"):
        return "pdf"
    if low.endswith(IMG_EXT):
        return "image"
    if low.endswith((".txt", ".md")):
        return "text"
    try:
        data.decode("utf-8")
        return "text"
    except Exception:
        return "unknown"


def download(url):
    req = urllib.request.Request(url, headers={"User-Agent": "manager-app-factory"})
    with urllib.request.urlopen(req, timeout=60) as r:
        data = r.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError(f"attachment over {MAX_BYTES // (1024*1024)}MB limit: {url}")
    if not data:
        raise ValueError(f"empty attachment: {url}")
    return data


def pdf_text(data):
    """Extract text with pypdf. Scanned/image-only PDFs yield little text;
    that is reported, not hidden."""
    try:
        from pypdf import PdfReader
    except ImportError:
        raise RuntimeError("pypdf not installed in workflow")
    reader = PdfReader(io.BytesIO(data))
    parts, pages = [], min(len(reader.pages), MAX_PDF_PAGES)
    for i in range(pages):
        try:
            parts.append(reader.pages[i].extract_text() or "")
        except Exception:
            parts.append("")
    text = "\n".join(parts).strip()
    return text[:MAX_PDF_CHARS], len(reader.pages)


def image_data_uri(data):
    """Downscale big images to max 1568px JPEG when Pillow is available."""
    try:
        from PIL import Image
        img = Image.open(io.BytesIO(data))
        if max(img.size) > 1568 or len(data) > 2 * 1024 * 1024:
            img = img.convert("RGB")
            img.thumbnail((1568, 1568))
            buf = io.BytesIO()
            img.save(buf, "JPEG", quality=82)
            data = buf.getvalue()
            return "data:image/jpeg;base64," + base64.b64encode(data).decode()
    except Exception:
        pass  # fall through with original bytes; size cap already applied
    mime = "image/png"
    if data[:3] == b"\xff\xd8\xff":
        mime = "image/jpeg"
    elif data[:4] == b"RIFF":
        mime = "image/webp"
    elif data[:6] in (b"GIF87a", b"GIF89a"):
        mime = "image/gif"
    return f"data:{mime};base64," + base64.b64encode(data).decode()


def collect(body, log=print):
    """Return (images=[data_uri], pdf_texts=[str], warnings=[str])."""
    images, texts, warnings = [], [], []
    for url in parse_attachment_urls(body):
        try:
            data = download(url)
            kind = sniff_kind(data, url)
            if kind == "pdf":
                text, pages = pdf_text(data)
                if len(text) < 40:
                    warnings.append(
                        f"PDF {url}: extracted almost no text ({pages} pages) "
                        "- probably scanned/image-only, summary will be thin")
                texts.append(f"[PDF {url}, {pages} pages]\n{text}")
                log(f"attachment PDF ok: {url} ({pages} pages, {len(text)} chars)")
            elif kind == "text":
                text = data.decode("utf-8", "replace")[:MAX_PDF_CHARS]
                texts.append(f"[text file {url}]\n{text}")
                log(f"attachment text ok: {url} ({len(text)} chars)")
            elif kind == "image":
                images.append(image_data_uri(data))
                log(f"attachment image ok: {url} ({len(data)} bytes)")
            else:
                warnings.append(f"attachment skipped, unknown type: {url}")
        except Exception as e:
            warnings.append(f"attachment failed: {url} ({e})")
            log("attachment FAILED:", url, e)
    return images, texts, warnings


def summary_prompt(request_title, pdf_texts, n_images):
    parts = [f"Request: {request_title}",
             f"Attached: {n_images} image(s), {len(pdf_texts)} PDF(s).",
             "Summarize ALL attachments for the build spec, in Hebrew if the "
             "request is Hebrew: what each image/PDF shows, exact text "
             "content, requirements, design details (layout, colors, "
             "typography), numbers and constraints. Be concrete; quote "
             "important text verbatim. If an attachment is unclear, say so."]
    if pdf_texts:
        parts.append("PDF text:\n" + "\n\n".join(pdf_texts)[:MAX_PDF_CHARS])
    return "\n\n".join(parts)
