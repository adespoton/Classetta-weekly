"""Rich-text notes are stored as Markdown and rendered for display."""

from platterdex.notes import html_to_markdown, markdown_to_html, note_summary


def test_rich_text_preserves_links_and_urls():
    html = ('<p>Read <a href="https://example.com/a">the manual</a>.</p>'
            '<p>See https://example.org/b for details.</p>')
    md = html_to_markdown(html)
    assert '[the manual](https://example.com/a)' in md
    assert 'https://example.org/b' in md
    rendered = markdown_to_html(md)
    assert 'href="https://example.com/a"' in rendered
    assert 'https://example.org/b' in rendered


def test_markdown_round_trip():
    md = "**bold** and [link](https://example.com)\n\n- one\n- two"
    rendered = markdown_to_html(md)
    assert '<strong>bold</strong>' in rendered
    assert '<a href="https://example.com">link</a>' in rendered
    assert note_summary(md, 20).endswith('…')
