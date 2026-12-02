"""Content negotiation (Accept) and HAL JSON / HAL XML serialization."""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET

from flask import request

from .problems import ApiProblem

HAL_JSON = "application/hal+json"
JSON = "application/json"
HAL_XML = "application/hal+xml"
XML = "application/xml"

# Server preference order; the first one is the default when there is no Accept header.
API_TYPES = [HAL_JSON, JSON, HAL_XML, XML]
XML_TYPES = {HAL_XML, XML}


def negotiate(offers: list[str] | None = None) -> str:
    """Pick the representation media type for the request or raise 406."""
    offers = offers or API_TYPES
    accept = request.accept_mimetypes
    if not accept:  # no (or empty) Accept header: anything goes
        return offers[0]
    best = accept.best_match(offers)
    if best is None:
        raise ApiProblem(
            406,
            "None of the media types in the Accept header can be produced for this resource.",
            available=list(offers),
        )
    return best


def _listify(value) -> list:
    return value if isinstance(value, list) else [value]


def _singular(name: str) -> str:
    if name.endswith("ies"):
        return name[:-3] + "y"
    if name.endswith("s") and len(name) > 1:
        return name[:-1]
    return "item"


def _add_property(parent: ET.Element, name: str, value) -> None:
    el = ET.SubElement(parent, name)
    if value is None:
        return
    if isinstance(value, bool):
        el.text = "true" if value else "false"
    elif isinstance(value, dict):
        for key, inner in value.items():
            _add_property(el, key, inner)
    elif isinstance(value, (list, tuple)):
        child = _singular(name)
        for item in value:
            _add_property(el, child, item)
    else:
        el.text = str(value)


def _hal_resource(doc: dict, parent: ET.Element | None = None, rel: str | None = None) -> ET.Element:
    links = doc.get("_links", {})
    if parent is None:
        el = ET.Element("resource")
    else:
        el = ET.SubElement(parent, "resource")
    if rel:
        el.set("rel", rel)
    self_link = links.get("self")
    if isinstance(self_link, dict) and "href" in self_link:
        el.set("href", self_link["href"])

    for link_rel, value in links.items():
        if link_rel == "self":
            continue
        for link in _listify(value):
            attrs = {"rel": link_rel}
            for key in ("name", "href", "title", "type", "templated", "hreflang", "deprecation"):
                if key in link:
                    attr = link[key]
                    attrs[key] = ("true" if attr else "false") if isinstance(attr, bool) else str(attr)
            ET.SubElement(el, "link", attrs)

    for key, value in doc.items():
        if key.startswith("_"):
            continue
        _add_property(el, key, value)

    for emb_rel, value in doc.get("_embedded", {}).items():
        for item in _listify(value):
            _hal_resource(item, el, emb_rel)
    return el


def to_hal_xml(doc: dict) -> bytes:
    """Serialize a HAL document following draft-michaud-xml-hal."""
    root = _hal_resource(doc)
    ET.indent(root)
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def serialize(doc: dict, media_type: str) -> tuple[bytes, str]:
    """Return (body, Content-Type header value)."""
    if media_type in XML_TYPES:
        return to_hal_xml(doc), f"{media_type}; charset=utf-8"
    return json.dumps(doc, ensure_ascii=False, indent=2).encode("utf-8"), media_type
