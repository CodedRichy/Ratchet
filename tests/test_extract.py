from ratchet.extract import extract

HTML = """<html><head><title> Widget
  Shop </title>
<meta name="description" content="Fine widgets">
<link rel="canonical" href="/w/1">
<script type="application/ld+json">{"@type": "Product", "name": "Widget"}</script>
<style>body{color:red}</style></head>
<body><h1>Widget</h1><p>Buy   now</p><p>Cheap</p>
<script>var hidden = "nope";</script>
<a href="/a#top">A</a><a href="/a">dupe</a><a href="https://other.example/x">out</a>
<a href="mailto:x@y.z">mail</a><a href="javascript:void(0)">js</a><a href="#frag">f</a>
</body></html>"""


def test_title_meta_canonical():
    p = extract(HTML, "https://shop.example/w/1?x=1")
    assert p.title == "Widget Shop"
    assert p.meta["description"] == "Fine widgets"
    assert p.canonical == "https://shop.example/w/1"


def test_text_drops_scripts_and_keeps_blocks_apart():
    p = extract(HTML, "https://shop.example/")
    assert "hidden" not in p.text and "color:red" not in p.text
    assert p.text.splitlines()[:3] == ["Widget", "Buy now", "Cheap"]


def test_links_are_absolute_deduped_and_http_only():
    p = extract(HTML, "https://shop.example/")
    assert p.links == ["https://shop.example/a", "https://other.example/x"]
    assert p.same_site_links() == ["https://shop.example/a"]


def test_json_ld_reuses_sources_parser():
    assert extract(HTML, "https://shop.example/").json_ld[0]["name"] == "Widget"


MD = """---
title: "Cloudflare Docs"
description: Connect, protect, build.
---

[Skip](#main)

# Developer Docs

Intro text.

[Get started](/start) ![](https://x.example/i.svg) [out](https://other.example/a#f)
[again](/start) [mail](mailto:a@b.c)
"""


def test_markdown_front_matter_title_links_and_images():
    p = extract(MD, "https://docs.example/", "text/markdown; charset=utf-8")
    assert p.title == "Cloudflare Docs"
    assert p.meta["description"] == "Connect, protect, build."
    assert p.links == ["https://docs.example/start", "https://other.example/a"]
    assert "x.example" not in p.text and "Intro text." in p.text


def test_markdown_title_falls_back_to_first_h1():
    assert extract("# Plain\n\nbody", "https://a.example/", "text/markdown").title == "Plain"


def test_html_is_still_html_without_a_markdown_content_type():
    assert extract("<title>T</title>", "https://a.example/", "text/html").title == "T"


def test_malformed_and_empty_input_do_not_raise():
    assert extract("", "https://a.example/").text == ""
    assert extract("<div><p>unclosed <b>bold", "https://a.example/").text == "unclosed bold"
