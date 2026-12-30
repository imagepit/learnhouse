"""A static SVG subset for illustrations in lessons. Never serve the uploaded XML."""

import asyncio
import re
from io import BytesIO
from uuid import uuid4
from xml.etree import ElementTree as ET

from defusedxml import ElementTree as SafeET
from defusedxml.common import DefusedXmlException
from fastapi import HTTPException, UploadFile

from src.services.blocks.schemas.files import BlockFile
from src.services.utils.upload_content import upload_content

MAX_BYTES = 2 * 1024 * 1024
_NS = "http://www.w3.org/2000/svg"
_XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"
# draw.io emits this literal declaration even for self-contained SVGs.
_DRAWIO_DTD = (
    b'<!DOCTYPE svg PUBLIC "-//W3C//DTD SVG 1.1//EN" "http://www.w3.org/Graphics/SVG/1.1/DTD/svg11.dtd">'
)
_SHAPES = set("path rect circle ellipse polygon polyline line text".split())
_TAGS = _SHAPES | set("g defs clipPath tspan title desc marker linearGradient radialGradient stop".split())
_GEOMETRY = set(
    """
    id viewBox preserveAspectRatio x y x1 x2 y1 y2 dx dy cx cy r rx ry width height
    transform d points pathLength textLength lengthAdjust rotate clipPathUnits
    markerWidth markerHeight markerUnits refX refY orient gradientUnits gradientTransform
    spreadMethod offset fx fy
""".split()
)
_PAINT = set(
    """
    color fill fill-opacity fill-rule stroke stroke-opacity stroke-width stroke-linejoin
    stroke-miterlimit stroke-linecap stroke-dasharray stroke-dashoffset opacity
    clip-path clip-rule font-family font-size font-style font-weight text-anchor
    text-decoration dominant-baseline alignment-baseline baseline-shift letter-spacing
    word-spacing direction vector-effect shape-rendering visibility display
    marker-start marker-mid marker-end stop-color stop-opacity
""".split()
)
_LOCAL = re.compile(r"url\(#[A-Za-z_][\w.-]*\)")
_COLOR = re.compile(r"#[0-9a-fA-F]{3,8}|[a-zA-Z]+|(?:rgb|hsl)a?\([0-9.,% +\-/]+\)")
_ERROR = (
    "Use a static SVG with shapes and plain text. In draw.io, turn off "
    "Formatted Text and Word Wrap before exporting, or upload a PNG."
)


def _presentation(key: str, value: str) -> None:
    if key not in _PAINT:
        raise ValueError
    if key in {"clip-path", "marker-start", "marker-mid", "marker-end"}:
        if value != "none" and not _LOCAL.fullmatch(value):
            raise ValueError
    elif key in {"fill", "stroke", "color", "stop-color"}:
        if not (_COLOR.fullmatch(value) or _LOCAL.fullmatch(value)):
            raise ValueError
    elif not re.fullmatch(r"""[\w\s.%,'"+-]+""", value):
        raise ValueError


def _attributes(element: ET.Element) -> dict[str, str]:
    # Serialize only SVG attributes. Drop the editable mxfile, editor IDs and
    # pointer hints. Never copy user CSS, XML namespace declarations or hrefs.
    attrs = {}
    for key, value in element.attrib.items():
        if key in {"content", "version", "data-cell-id", "pointer-events", "style", "role", "aria-label"}:
            continue
        if key not in _GEOMETRY and key != _XML_SPACE:
            _presentation(key, value)
        attrs[key] = value

    for declaration in element.get("style", "").split(";"):
        if not declaration.strip():
            continue
        key, _, value = declaration.partition(":")
        key, value = key.strip(), value.strip()
        if "url(" in value.lower() and not _LOCAL.fullmatch(value):
            raise ValueError
        # draw.io supplies light colours as literal fill/stroke attributes.
        if key in {"background", "background-color", "color-scheme"}:
            continue
        if key in {"stroke", "fill"} and key in attrs and value.startswith("light-dark("):
            continue
        _presentation(key, value)
        attrs[key] = value
    return attrs


def _render(data: bytes) -> bytes:
    depth = count = 0
    has_shape = False
    parser = SafeET.iterparse(
        BytesIO(data.replace(_DRAWIO_DTD, b"", 1)),
        events=("start", "end"),
        forbid_dtd=True,
        forbid_entities=True,
        forbid_external=True,
    )
    for event, element in parser:
        if event == "end":
            depth -= 1
            continue
        depth += 1
        count += 1
        if depth > 64 or count > 10_000:
            raise ValueError
        tag = element.tag.removeprefix(f"{{{_NS}}}")
        if depth == 1:
            if tag != "svg":
                raise ValueError
        elif tag not in _TAGS:
            raise ValueError
        has_shape |= tag in _SHAPES
        element.tag = tag
        element.attrib = _attributes(element)
    if not has_shape:
        raise ValueError
    parser.root.set("xmlns", _NS)
    return ET.tostring(parser.root, encoding="utf-8")


async def save_lesson_svg(file: UploadFile, org: str, course: str, activity: str, block: str) -> BlockFile:
    mime = (file.content_type or "").split(";")[0].strip().lower()
    if mime not in {"", "application/octet-stream", "image/svg+xml"}:
        raise HTTPException(415, _ERROR)
    data = await file.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise HTTPException(413, "SVG diagrams must be 2 MB or smaller.")
    try:
        svg = await asyncio.to_thread(_render, data)
    except (ET.ParseError, DefusedXmlException, LookupError, ValueError) as exc:
        raise HTTPException(415, _ERROR) from exc

    file_id = f"diagram_{uuid4().hex}"
    await upload_content(
        directory=f"courses/{course}/activities/{activity}/dynamic/blocks/imageBlock/{block}",
        type_of_dir="orgs",
        uuid=org,
        file_binary=svg,
        file_and_format=f"{file_id}.svg",
        allowed_formats=["svg"],
    )
    return BlockFile(
        file_id=file_id,
        file_format="svg",
        file_name=file.filename or f"{file_id}.svg",
        file_type="image/svg+xml",
        file_size=len(svg),
        activity_uuid=activity,
    )
