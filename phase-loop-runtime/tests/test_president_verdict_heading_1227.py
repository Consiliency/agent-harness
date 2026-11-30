"""Regression tests for Consiliency/agent-harness#1227:
``panel_invoker._president_finding_paragraphs`` strips orphaned terminal-verdict
headings when a real terminal vote line is removed, while preserving genuinely
empty headings when no vote was emitted and never eating substantive critique."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from harden_tdd_guard import invoke_sanctioned_board_control
from phase_loop_runtime.advisor_board.fixtures import DEFAULT_SEATS
from phase_loop_runtime.advisor_board.schema import Board
from phase_loop_runtime.panel_invoker import (
    PRESIDENT_PENDING_FILENAME,
    PanelLegResult,
    PresidentPolicyError,
    ReviewLandingTier,
    _derive_president_findings_from_legs,
    _legacy_president_finding_paragraphs,
    _president_finding_paragraphs,
    _president_legs_digest,
    _president_legs_record,
    _president_prompt,
    _resume_native_president,
    president_findings_from_legs,
    terminal_verdict,
)
from phase_loop_runtime.president_adapter import prompt_findings
from phase_loop_runtime.president_operation import brief_digest, findings_digest


@pytest.mark.parametrize(
    "heading",
    [
        "## 6. Terminal Verdict",
        "### Terminal Verdict",
        "# Verdict",
        "## 6) Final Verdict:",
        "### Section 6 — Terminal Verdict ###",
        "#### **6. Terminal Verdict**",
        "**Terminal Verdict**",
        "**Terminal Verdict:**",
        "Terminal Verdict:",
        "Final Verdict:",
        "Verdict:",
    ],
)
@pytest.mark.parametrize(
    "vote",
    [
        "AGREE",
        "PARTIALLY AGREE",
        "DISAGREE",
        "**AGREE**",
        "`AGREE`",
        "- AGREE",
        "> AGREE",
        "1. AGREE",
        "VERDICT: AGREE",
        "VERDICT: - **AGREE**",
    ],
)
def test_orphaned_verdict_heading_is_omitted_when_vote_is_stripped(heading: str, vote: str) -> None:
    text = f"Lock ordering is sound.\n\n{heading}\n\n{vote}\n"
    assert terminal_verdict(text) in {"AGREE", "PARTIALLY AGREE", "DISAGREE"}
    assert _president_finding_paragraphs(text) == ["Lock ordering is sound."]


def test_setext_heading_and_thematic_break_above_verdict_are_stripped() -> None:
    setext = "Finding A.\n\nTerminal Verdict\n================\n\nAGREE\n"
    assert terminal_verdict(setext) == "AGREE"
    assert _president_finding_paragraphs(setext) == ["Finding A."]

    short_setext = "Finding A.\n\nTerminal Verdict\n=\n\nAGREE\n"
    assert terminal_verdict(short_setext) == "AGREE"
    assert _president_finding_paragraphs(short_setext) == ["Finding A."]

    with_hr = "Finding A.\n\n---\n\n## 6. Terminal Verdict\n\nAGREE\n"
    assert terminal_verdict(with_hr) == "AGREE"
    assert _president_finding_paragraphs(with_hr) == ["Finding A."]

    tight_star_break = "Finding A.\n***\n## 6. Terminal Verdict\nAGREE\n"
    assert terminal_verdict(tight_star_break) == "AGREE"
    assert _president_finding_paragraphs(tight_star_break) == ["Finding A."]

    spaced_dash_break = "Finding A.\n- - -\n## Terminal Verdict\nAGREE\n"
    assert terminal_verdict(spaced_dash_break) == "AGREE"
    assert _president_finding_paragraphs(spaced_dash_break) == ["Finding A."]

    star_break_before_setext = "Finding A.\n***\nTerminal Verdict\n=\n\nAGREE\n"
    assert terminal_verdict(star_break_before_setext) == "AGREE"
    assert _president_finding_paragraphs(star_break_before_setext) == ["Finding A."]

    star_break_before_bold = "Finding A.\n***\n**Terminal Verdict:**\n\nAGREE\n"
    assert terminal_verdict(star_break_before_bold) == "AGREE"
    assert _president_finding_paragraphs(star_break_before_bold) == ["Finding A."]

    standalone_dash_before_setext = "Finding A.\n\n---\nTerminal Verdict\n=\n\nAGREE\n"
    assert terminal_verdict(standalone_dash_before_setext) == "AGREE"
    assert _president_finding_paragraphs(standalone_dash_before_setext) == ["Finding A."]

    # Up to 3 leading spaces remain valid CommonMark ATX headings / thematic breaks.
    three_space_heading = "Finding A.\n\n   ***\n\n   ## Terminal Verdict\n\nAGREE\n"
    assert terminal_verdict(three_space_heading) == "AGREE"
    assert _president_finding_paragraphs(three_space_heading) == ["Finding A."]

    # A tight `---` directly beneath prose is a Setext heading underline, NOT a thematic break.
    tight_dash_setext = "Finding A\n---\n## 6. Terminal Verdict\nAGREE\n"
    assert terminal_verdict(tight_dash_setext) == "AGREE"
    assert _president_finding_paragraphs(tight_dash_setext) == ["Finding A ---"]

    # ATX heading ends its block, so a following Setext heading or `---` thematic break is recognized.
    atx_before_setext = "# Finding\nTerminal Verdict\n=\n\nAGREE\n"
    assert terminal_verdict(atx_before_setext) == "AGREE"
    assert _president_finding_paragraphs(atx_before_setext) == ["# Finding"]

    atx_before_dash_break = "# Finding\n---\n## Terminal Verdict\nAGREE\n"
    assert terminal_verdict(atx_before_dash_break) == "AGREE"
    assert _president_finding_paragraphs(atx_before_dash_break) == ["# Finding"]

    # After a Setext underline `---`, a second `---` is a thematic break (and a following Setext is distinct).
    double_dash_after_setext = "Finding\n---\n---\n## Terminal Verdict\nAGREE\n"
    assert terminal_verdict(double_dash_after_setext) == "AGREE"
    assert _president_finding_paragraphs(double_dash_after_setext) == ["Finding ---"]

    setext_after_setext = "Finding\n---\nTerminal Verdict\n=\n\nAGREE\n"
    assert terminal_verdict(setext_after_setext) == "AGREE"
    assert _president_finding_paragraphs(setext_after_setext) == ["Finding ---"]

    # Unindented `---` after a list item or blockquote ends the container and is a thematic break,
    # whereas `  ---` indented to the list item's content column is a Setext underline inside it.
    list_before_dash_break = "- Finding\n---\n## Terminal Verdict\nAGREE\n"
    assert terminal_verdict(list_before_dash_break) == "AGREE"
    assert _president_finding_paragraphs(list_before_dash_break) == ["- Finding"]

    ordered_list_before_dash_break = "1. Finding\n---\n## Terminal Verdict\nAGREE\n"
    assert terminal_verdict(ordered_list_before_dash_break) == "AGREE"
    assert _president_finding_paragraphs(ordered_list_before_dash_break) == ["1. Finding"]

    blockquote_before_dash_break = "> Finding\n---\n## Terminal Verdict\nAGREE\n"
    assert terminal_verdict(blockquote_before_dash_break) == "AGREE"
    assert _president_finding_paragraphs(blockquote_before_dash_break) == ["> Finding"]

    list_indented_setext = "- Finding\n  ---\n## Terminal Verdict\nAGREE\n"
    assert terminal_verdict(list_indented_setext) == "AGREE"
    assert _president_finding_paragraphs(list_indented_setext) == ["- Finding ---"]

    # A single-line closed HTML comment ends its block so a following Setext heading is stripped.
    closed_html_comment_before_setext = "Finding.\n\n<!-- note -->\nTerminal Verdict\n=\n\nAGREE\n"
    assert terminal_verdict(closed_html_comment_before_setext) == "AGREE"
    assert _president_finding_paragraphs(closed_html_comment_before_setext) == [
        "Finding.",
        "<!-- note -->",
    ]

    # Without an orphaned verdict heading, a standalone thematic break before `AGREE` is preserved
    # (does not drop unrelated paragraphs or shift finding IDs).
    standalone_hr_without_heading = "Finding.\n\n***\n\nAGREE\n"
    assert terminal_verdict(standalone_hr_without_heading) == "AGREE"
    assert _president_finding_paragraphs(standalone_hr_without_heading) == ["Finding.", "***"]


def test_indented_code_examples_are_preserved_as_findings() -> None:
    """CommonMark indented code, fenced code, and raw HTML blocks carry literal text,
    not headings, thematic breaks, or formatted votes, and must stay intact in findings."""
    four_space_atx = "Example heading:\n\n    ## Verdict\n\nAGREE\n"
    assert terminal_verdict(four_space_atx) == "AGREE"
    assert _president_finding_paragraphs(four_space_atx) == ["Example heading:", "## Verdict"]

    tab_atx = "Example heading:\n\n\t## Verdict\n\nAGREE\n"
    assert terminal_verdict(tab_atx) == "AGREE"
    assert _president_finding_paragraphs(tab_atx) == ["Example heading:", "## Verdict"]

    space_tab_atx = "Example heading:\n\n  \t## Verdict\n\nAGREE\n"
    assert terminal_verdict(space_tab_atx) == "AGREE"
    assert _president_finding_paragraphs(space_tab_atx) == ["Example heading:", "## Verdict"]

    four_space_setext = "Example heading:\n\n    Terminal Verdict\n    =\n\nAGREE\n"
    assert terminal_verdict(four_space_setext) == "AGREE"
    assert _president_finding_paragraphs(four_space_setext) == ["Example heading:", "Terminal Verdict ="]

    four_space_hr = "Example rule:\n\n    ***\n\n## Terminal Verdict\n\nAGREE\n"
    assert terminal_verdict(four_space_hr) == "AGREE"
    assert _president_finding_paragraphs(four_space_hr) == ["Example rule:", "***"]

    four_space_formatted_vote = "Example vote:\n\n    **AGREE**\n"
    assert _president_finding_paragraphs(four_space_formatted_vote) == ["Example vote:", "**AGREE**"]

    tab_formatted_vote = "Example vote:\n\n\t- AGREE\n"
    assert _president_finding_paragraphs(tab_formatted_vote) == ["Example vote:", "- AGREE"]

    fenced_formatted_vote = "Example vote:\n\n~~~markdown\n**AGREE**\n"
    assert _president_finding_paragraphs(fenced_formatted_vote) == [
        "Example vote:",
        "~~~markdown **AGREE**",
    ]

    fenced_heading = "```markdown\n## Terminal Verdict\n\nAGREE\n"
    assert _president_finding_paragraphs(fenced_heading) == ["```markdown ## Terminal Verdict"]

    html_div_heading = "Finding.\n\n<div>\n## Terminal Verdict\n\nAGREE\n"
    assert terminal_verdict(html_div_heading) == "AGREE"
    assert _president_finding_paragraphs(html_div_heading) == [
        "Finding.",
        "<div> ## Terminal Verdict",
    ]

    html_pre_formatted_vote = "Example:\n\n<pre>\n**AGREE**\n"
    assert _president_finding_paragraphs(html_pre_formatted_vote) == [
        "Example:",
        "<pre> **AGREE**",
    ]

    html_comment_heading = "Finding.\n\n<!--\n\n## Terminal Verdict\n\nAGREE\n"
    assert terminal_verdict(html_comment_heading) == "AGREE"
    assert _president_finding_paragraphs(html_comment_heading) == [
        "Finding.",
        "<!--",
        "## Terminal Verdict",
    ]


def test_list_and_blockquote_container_nesting_matches_commonmark() -> None:
    """CommonMark container-stack cases: literal blocks opened inside list items stay
    protected, dedenting out of a list closes its inner fence so a following top-level
    verdict is stripped, and a top-level vote never deletes a heading nested inside a
    preceding list item."""
    list_fenced_vote = "- ~~~markdown\n  **AGREE**\n"
    assert _president_finding_paragraphs(list_fenced_vote) == ["- ~~~markdown **AGREE**"]

    list_html_heading = "- <pre>\n  ## Terminal Verdict\n  AGREE\n"
    assert _president_finding_paragraphs(list_html_heading) == ["- <pre> ## Terminal Verdict"]

    list_fence_closed_on_dedent = (
        "- Example\n  ~~~markdown\n  sample\n\n## Terminal Verdict\n**AGREE**\n"
    )
    assert terminal_verdict(list_fence_closed_on_dedent) == "AGREE"
    assert _president_finding_paragraphs(list_fence_closed_on_dedent) == [
        "- Example ~~~markdown sample"
    ]

    blockquote_fence_closed_on_blank = (
        "> Example\n> ~~~markdown\n> sample\n\n## Terminal Verdict\n**AGREE**\n"
    )
    assert terminal_verdict(blockquote_fence_closed_on_blank) == "AGREE"
    assert _president_finding_paragraphs(blockquote_fence_closed_on_blank) == [
        "> Example > ~~~markdown > sample"
    ]

    loose_list_nested_heading = "- Finding\n\n  ## Terminal Verdict\n\nAGREE\n"
    assert terminal_verdict(loose_list_nested_heading) == "AGREE"
    assert _president_finding_paragraphs(loose_list_nested_heading) == [
        "- Finding",
        "## Terminal Verdict",
    ]

    loose_list_nested_setext = "- Finding\n\n  Terminal Verdict\n  =\n\nAGREE\n"
    assert terminal_verdict(loose_list_nested_setext) == "AGREE"
    assert _president_finding_paragraphs(loose_list_nested_setext) == [
        "- Finding",
        "Terminal Verdict =",
    ]

    nested_list_formatted_vote = "- Finding\n\n  **AGREE**\n"
    assert _president_finding_paragraphs(nested_list_formatted_vote) == [
        "- Finding",
        "**AGREE**",
    ]

    blockquote_lazy_formatted_vote = "> The sample vote is\n**AGREE**\n"
    assert _president_finding_paragraphs(blockquote_lazy_formatted_vote) == [
        "> The sample vote is **AGREE**",
    ]

    list_lazy_formatted_vote = "- The sample vote is\n**AGREE**\n"
    assert _president_finding_paragraphs(list_lazy_formatted_vote) == [
        "- The sample vote is **AGREE**",
    ]

    double_nested_vote_wrapper = "> - **AGREE**\n"
    assert _president_finding_paragraphs(double_nested_vote_wrapper) == [
        "> - **AGREE**",
    ]

    # CommonMark §5.3: sibling numbered list item starts at its own content indent, so a
    # 3-space-indented heading under `2. ` belongs to item 2 and must not be deleted.
    numbered_list_sibling_heading = (
        "1.  First finding\n2. Second finding\n   ## Terminal Verdict\n\nAGREE\n"
    )
    assert terminal_verdict(numbered_list_sibling_heading) == "AGREE"
    assert _president_finding_paragraphs(numbered_list_sibling_heading) == [
        "1. First finding 2. Second finding ## Terminal Verdict",
    ]

    # Formatted vote directly beneath a standalone top-level verdict label (no blank line).
    tight_bold_label_and_vote = "Finding A.\n\n**Terminal Verdict:**\n**AGREE**\n"
    assert terminal_verdict(tight_bold_label_and_vote) == "AGREE"
    assert _president_finding_paragraphs(tight_bold_label_and_vote) == ["Finding A."]

    # Final item of a critique list is NOT a standalone vote wrapper and must stay intact.
    critique_list_ending_in_vote = "- Allowed tokens include:\n- **AGREE**\n"
    assert _president_finding_paragraphs(critique_list_ending_in_vote) == [
        "- Allowed tokens include: - **AGREE**",
    ]

    loose_critique_list_ending_in_vote = "- Allowed tokens include:\n\n- **AGREE**\n"
    assert _president_finding_paragraphs(loose_critique_list_ending_in_vote) == [
        "- Allowed tokens include:",
        "- **AGREE**",
    ]

    # Single-item list or quote directly under critique prose (or introduced by `:` across
    # a blank line) stays intact, while wrapped votes after explicit verdict headings,
    # thematic breaks, or closing code fences are still stripped.
    prose_with_single_bullet_vote = "The validator incorrectly accepts this token:\n- **AGREE**\n"
    assert _president_finding_paragraphs(prose_with_single_bullet_vote) == [
        "The validator incorrectly accepts this token: - **AGREE**",
    ]

    prose_colon_blank_single_bullet_vote = (
        "The validator incorrectly accepts this token:\n\n- **AGREE**\n"
    )
    assert _president_finding_paragraphs(prose_colon_blank_single_bullet_vote) == [
        "The validator incorrectly accepts this token:",
        "- **AGREE**",
    ]

    bold_colon_blank_single_bullet_vote = (
        "**The validator incorrectly accepts this token:**\n\n- **AGREE**\n"
    )
    assert _president_finding_paragraphs(bold_colon_blank_single_bullet_vote) == [
        "**The validator incorrectly accepts this token:**",
        "- **AGREE**",
    ]

    atx_heading_tight_bullet_vote = "### Token the validator incorrectly accepts:\n- **AGREE**\n"
    assert _president_finding_paragraphs(atx_heading_tight_bullet_vote) == [
        "### Token the validator incorrectly accepts: - **AGREE**",
    ]

    setext_heading_tight_bullet_vote = (
        "Token the validator incorrectly accepts:\n===\n- **AGREE**\n"
    )
    assert _president_finding_paragraphs(setext_heading_tight_bullet_vote) == [
        "Token the validator incorrectly accepts: === - **AGREE**",
    ]

    # Top-level standalone formatted tokens introduced by critique headings or colon prose also stay intact.
    atx_heading_tight_top_level_vote = "### Token the validator incorrectly accepts:\n**AGREE**\n"
    assert _president_finding_paragraphs(atx_heading_tight_top_level_vote) == [
        "### Token the validator incorrectly accepts: **AGREE**",
    ]

    atx_heading_blank_top_level_vote = "### Token the validator incorrectly accepts\n\n**AGREE**\n"
    assert _president_finding_paragraphs(atx_heading_blank_top_level_vote) == [
        "### Token the validator incorrectly accepts",
        "**AGREE**",
    ]

    setext_heading_blank_top_level_vote = (
        "Token the validator incorrectly accepts\n===\n\n**AGREE**\n"
    )
    assert _president_finding_paragraphs(setext_heading_blank_top_level_vote) == [
        "Token the validator incorrectly accepts ===",
        "**AGREE**",
    ]

    bold_colon_blank_top_level_vote = (
        "**The validator incorrectly accepts this token:**\n\n**AGREE**\n"
    )
    assert _president_finding_paragraphs(bold_colon_blank_top_level_vote) == [
        "**The validator incorrectly accepts this token:**",
        "**AGREE**",
    ]

    hr_before_tight_bullet_vote = "Finding A.\n\n---\n- **AGREE**\n"
    assert terminal_verdict(hr_before_tight_bullet_vote) == "AGREE"
    assert _president_finding_paragraphs(hr_before_tight_bullet_vote) == ["Finding A.", "---"]

    fence_before_tight_bullet_vote = "Finding A.\n\n```\ncode\n```\n- **AGREE**\n"
    assert terminal_verdict(fence_before_tight_bullet_vote) == "AGREE"
    assert _president_finding_paragraphs(fence_before_tight_bullet_vote) == [
        "Finding A.",
        "``` code ```",
    ]

    verdict_colon_label_blank_bullet_vote = "Finding A.\n\nTerminal Verdict:\n\n- **AGREE**\n"
    assert terminal_verdict(verdict_colon_label_blank_bullet_vote) == "AGREE"
    assert _president_finding_paragraphs(verdict_colon_label_blank_bullet_vote) == ["Finding A."]

    heading_with_tight_bullet_vote = "Finding A.\n\n## Terminal Verdict\n- **AGREE**\n"
    assert terminal_verdict(heading_with_tight_bullet_vote) == "AGREE"
    assert _president_finding_paragraphs(heading_with_tight_bullet_vote) == ["Finding A."]

    # Multi-layer emphasis and trailing colon outside emphasis on verdict headings still strip.
    italic_colon_heading = "Finding A.\n\n### *Terminal Verdict*:\n\n**AGREE**\n"
    assert terminal_verdict(italic_colon_heading) == "AGREE"
    assert _president_finding_paragraphs(italic_colon_heading) == ["Finding A."]

    bold_italic_heading = "Finding A.\n\n### ***Terminal Verdict***\n\n**AGREE**\n"
    assert terminal_verdict(bold_italic_heading) == "AGREE"
    assert _president_finding_paragraphs(bold_italic_heading) == ["Finding A."]

    # CommonMark §5.2: zero-padded ordered marker `01.` has numeric start value 1 and
    # interrupts a paragraph, so a following unindented `---` is a thematic break.
    zero_padded_ordered_list = "Finding.\n01. Example\n---\n\n**AGREE**\n"
    assert terminal_verdict(zero_padded_ordered_list) == "AGREE"
    assert _president_finding_paragraphs(zero_padded_ordered_list) == [
        "Finding. 01. Example ---",
    ]

    # Lowercase tokens respect literal-block protection (only exact pre-#1227 uppercase bypasses).
    fenced_lowercase_agree = "~~~text\nagree\n"
    assert _president_finding_paragraphs(fenced_lowercase_agree) == ["~~~text agree"]

    indented_lowercase_agree = "Finding A.\n\n## Terminal Verdict\n\n    agree\n"
    assert _president_finding_paragraphs(indented_lowercase_agree) == [
        "Finding A.",
        "## Terminal Verdict",
        "agree",
    ]

    # Indented uppercase `    AGREE` keeps legacy token stripping but MUST NOT trigger
    # heading cleanup because the token lived inside an indented code block.
    indented_uppercase_agree = "## Terminal Verdict\n\n    AGREE\n"
    assert _president_finding_paragraphs(indented_uppercase_agree) == ["## Terminal Verdict"]

    # By contrast, a tight indented line directly below a paragraph verdict label is a
    # CommonMark paragraph continuation (NOT an indented code block), so both the vote
    # and its orphaned label are stripped.
    tight_indented_uppercase_agree = "Finding A.\n\nTerminal Verdict:\n    AGREE\n"
    assert terminal_verdict(tight_indented_uppercase_agree) == "AGREE"
    assert _president_finding_paragraphs(tight_indented_uppercase_agree) == ["Finding A."]

    tight_indented_formatted_agree = "Finding A.\n\nTerminal Verdict:\n    **AGREE**\n"
    assert terminal_verdict(tight_indented_formatted_agree) == "AGREE"
    assert _president_finding_paragraphs(tight_indented_formatted_agree) == ["Finding A."]

    top_level_lowercase_agree = "Finding A.\n\n## Terminal Verdict\n\nagree\n"
    assert terminal_verdict(top_level_lowercase_agree) == "AGREE"
    assert _president_finding_paragraphs(top_level_lowercase_agree) == ["Finding A."]

    # CommonMark §2.1 & §2.2: only CRLF/LF/CR split lines and only ASCII space/tab is blank;
    # `\u00a0` and `\u2028` keep a raw HTML block open so `## Terminal Verdict` stays literal.
    nbsp_inside_html_block = "<div>\n\u00a0\n## Terminal Verdict\nAGREE\n"
    assert terminal_verdict(nbsp_inside_html_block) == "AGREE"
    assert _president_finding_paragraphs(nbsp_inside_html_block) == [
        "<div>",
        "## Terminal Verdict",
    ]

    line_sep_inside_html_block = "<div>\n\u2028\n## Terminal Verdict\nAGREE\n"
    assert terminal_verdict(line_sep_inside_html_block) == "AGREE"
    assert _president_finding_paragraphs(line_sep_inside_html_block) == [
        "<div>",
        "## Terminal Verdict",
    ]

    # CommonMark §2.2 & §4.6: form feed (\f) is valid whitespace after an HTML tag name,
    # so `<div\fclass=example>` opens a raw HTML block and preserves `## Terminal Verdict`.
    form_feed_html_div = "<div\fclass=example>\n## Terminal Verdict\nAGREE\n"
    assert terminal_verdict(form_feed_html_div) == "AGREE"
    assert _president_finding_paragraphs(form_feed_html_div) == [
        "<div class=example> ## Terminal Verdict",
    ]

    form_feed_html_pre = "<pre\fclass=example>\n**AGREE**\n"
    assert _president_finding_paragraphs(form_feed_html_pre) == [
        "<pre class=example> **AGREE**",
    ]

    # CommonMark §4.7: link reference definitions produce no visible block and must not
    # hide a preceding critique heading/colon intro from the formatted-vote guard.
    link_def_under_critique_heading = (
        "### Example of an invalid verdict\n\n[guide]: /docs\n**AGREE**\n"
    )
    assert _president_finding_paragraphs(link_def_under_critique_heading) == [
        "### Example of an invalid verdict",
        "[guide]: /docs **AGREE**",
    ]

    link_def_under_colon_prose = (
        "**The validator incorrectly accepts:**\n\n[guide]: /docs\n**AGREE**\n"
    )
    assert _president_finding_paragraphs(link_def_under_colon_prose) == [
        "**The validator incorrectly accepts:**",
        "[guide]: /docs **AGREE**",
    ]

    link_def_after_plain_finding = "Finding A.\n\n[guide]: /docs\n**AGREE**\n"
    assert terminal_verdict(link_def_after_plain_finding) == "AGREE"
    assert _president_finding_paragraphs(link_def_after_plain_finding) == [
        "Finding A.",
        "[guide]: /docs",
    ]

    # Link reference definitions between a verdict heading and the vote do not leave
    # the heading orphaned, and the reference definitions themselves stay preserved.
    link_def_between_heading_and_formatted_vote = (
        "Finding A.\n\n## Terminal Verdict\n\n[guide]: /docs\n**AGREE**\n"
    )
    assert terminal_verdict(link_def_between_heading_and_formatted_vote) == "AGREE"
    assert _president_finding_paragraphs(link_def_between_heading_and_formatted_vote) == [
        "Finding A.",
        "[guide]: /docs",
    ]

    link_def_between_heading_and_plain_vote = (
        "Finding A.\n\n---\n\n## Terminal Verdict\n\n[guide]: /docs\nAGREE\n"
    )
    assert terminal_verdict(link_def_between_heading_and_plain_vote) == "AGREE"
    assert _president_finding_paragraphs(link_def_between_heading_and_plain_vote) == [
        "Finding A.",
        "[guide]: /docs",
    ]

    # A token that is a link-reference destination (`last_kind == "link_def"`) keeps legacy
    # uppercase stripping but MUST NOT trigger heading removal.
    link_def_destination_agree = "Finding A.\n\n## Terminal Verdict\n\n[guide]:\nAGREE\n"
    assert _president_finding_paragraphs(link_def_destination_agree) == [
        "Finding A.",
        "## Terminal Verdict",
        "[guide]:",
    ]

    # Unicode line separator between or trailing a critique heading and a wrapped vote
    # must NOT blind the critique lookback.
    line_sep_under_critique_heading = (
        "### Token the validator incorrectly accepts\n\u2028\n> **AGREE**\n"
    )
    assert _president_finding_paragraphs(line_sep_under_critique_heading) == [
        "### Token the validator incorrectly accepts",
        "> **AGREE**",
    ]

    trailing_line_sep_critique_heading = (
        "### Token the validator incorrectly accepts\u2028\n> **AGREE**\n"
    )
    assert _president_finding_paragraphs(trailing_line_sep_critique_heading) == [
        "### Token the validator incorrectly accepts",
        "> **AGREE**",
    ]

    trailing_line_sep_critique_prose = (
        "The validator incorrectly accepts the token shown below\u2028\n> **AGREE**\n"
    )
    assert _president_finding_paragraphs(trailing_line_sep_critique_prose) == [
        "The validator incorrectly accepts the token shown below",
        "> **AGREE**",
    ]

    nbsp_after_intro_colon = "The validator incorrectly accepts this token:\u00a0\n\n> **AGREE**\n"
    assert _president_finding_paragraphs(nbsp_after_intro_colon) == [
        "The validator incorrectly accepts this token:",
        "> **AGREE**",
    ]

    nbsp_only_continuation_after_intro_colon = (
        "The validator incorrectly accepts this token:\n\u00a0\n\n> **AGREE**\n"
    )
    assert _president_finding_paragraphs(nbsp_only_continuation_after_intro_colon) == [
        "The validator incorrectly accepts this token:",
        "> **AGREE**",
    ]

    # Standalone closed HTML comments are non-visible annotations: lookback crosses them
    # (both for critique preservation and verdict-heading cleanup) while preserving the comment.
    html_comment_under_critique_heading = (
        "### Token the validator incorrectly accepts\n\n<!-- captured from fixture -->\n> **AGREE**\n"
    )
    assert _president_finding_paragraphs(html_comment_under_critique_heading) == [
        "### Token the validator incorrectly accepts",
        "<!-- captured from fixture --> > **AGREE**",
    ]

    html_comment_between_heading_and_vote = (
        "Finding A.\n\n## Terminal Verdict\n\n<!-- provider note -->\nAGREE\n"
    )
    assert terminal_verdict(html_comment_between_heading_and_vote) == "AGREE"
    assert _president_finding_paragraphs(html_comment_between_heading_and_vote) == [
        "Finding A.",
        "<!-- provider note -->",
    ]

    # A closed HTML comment containing U+2028 crosses cleanly for both critique lookback
    # and orphaned verdict-heading cleanup.
    html_comment_with_line_sep = (
        "### Token the validator incorrectly accepts\n\n<!-- fixture\u2028note -->\n> **AGREE**\n"
    )
    assert _president_finding_paragraphs(html_comment_with_line_sep) == [
        "### Token the validator incorrectly accepts",
        "<!-- fixture note --> > **AGREE**",
    ]

    html_comment_with_line_sep_under_verdict = (
        "Finding A.\n\n## Terminal Verdict\n\n<!-- fixture\u2028note -->\n> **AGREE**\n"
    )
    assert terminal_verdict(html_comment_with_line_sep_under_verdict) == "AGREE"
    assert _president_finding_paragraphs(html_comment_with_line_sep_under_verdict) == [
        "Finding A.",
        "<!-- fixture note -->",
    ]

    html_comment_with_trailing_line_sep_under_verdict = (
        "Finding A.\n\n## Terminal Verdict\n\n<!-- fixture -->\u2028\n> **AGREE**\n"
    )
    assert terminal_verdict(html_comment_with_trailing_line_sep_under_verdict) == "AGREE"
    assert _president_finding_paragraphs(html_comment_with_trailing_line_sep_under_verdict) == [
        "Finding A.",
        "<!-- fixture -->",
    ]

    # Visible prose between two HTML comments is real verdict reasoning, NOT a standalone comment,
    # and if it ends with an introductory colon it also preserves a following critique example.
    prose_between_html_comments = (
        "## Terminal Verdict\n\n<!-- note --> The validator ignores the lock. <!-- end -->\n\nAGREE\n"
    )
    assert terminal_verdict(prose_between_html_comments) == "AGREE"
    assert _president_finding_paragraphs(prose_between_html_comments) == [
        "## Terminal Verdict",
        "<!-- note --> The validator ignores the lock. <!-- end -->",
    ]

    colon_prose_between_html_comments = (
        "<!-- fixture --> The validator incorrectly accepts this token: <!-- end -->\n\n> **AGREE**\n"
    )
    assert _president_finding_paragraphs(colon_prose_between_html_comments) == [
        "<!-- fixture --> The validator incorrectly accepts this token: <!-- end -->",
        "> **AGREE**",
    ]

    paragraph_colon_before_trailing_inline_comment = (
        "The validator incorrectly accepts this token: <!-- fixture -->\n\n> **AGREE**\n"
    )
    assert _president_finding_paragraphs(paragraph_colon_before_trailing_inline_comment) == [
        "The validator incorrectly accepts this token: <!-- fixture -->",
        "> **AGREE**",
    ]

    paragraph_colon_before_multiline_comment = (
        "The validator incorrectly accepts this token: <!-- fixture\nnote -->\n\n> **AGREE**\n"
    )
    assert _president_finding_paragraphs(paragraph_colon_before_multiline_comment) == [
        "The validator incorrectly accepts this token: <!-- fixture note -->",
        "> **AGREE**",
    ]

    paragraph_colon_before_line_sep_comment = (
        "The validator incorrectly accepts this token: <!-- fixture\u2028note -->\n\n> **AGREE**\n"
    )
    assert _president_finding_paragraphs(paragraph_colon_before_line_sep_comment) == [
        "The validator incorrectly accepts this token: <!-- fixture note -->",
        "> **AGREE**",
    ]

    # Literal `<!--` inside a code span or backslash-escaped opener must NOT pair with a
    # later comment's `-->` and swallow an intervening introductory colon.
    code_span_comment_before_colon = (
        "The parser displays `<!--` literally.\n"
        "It incorrectly accepts this token: <!-- fixture -->\n\n> **AGREE**\n"
    )
    assert _president_finding_paragraphs(code_span_comment_before_colon) == [
        "The parser displays `<!--` literally. It incorrectly accepts this token: <!-- fixture -->",
        "> **AGREE**",
    ]

    escaped_comment_before_colon = (
        "The parser displays \\<!-- literally.\n"
        "It incorrectly accepts this token: <!-- fixture -->\n\n> **AGREE**\n"
    )
    assert _president_finding_paragraphs(escaped_comment_before_colon) == [
        "The parser displays \\<!-- literally. It incorrectly accepts this token: <!-- fixture -->",
        "> **AGREE**",
    ]

    html_attr_comment_before_colon = (
        'The parser renders <span title="<!--">sample</span> literally.\n'
        "It incorrectly accepts this token: <!-- fixture -->\n\n> **AGREE**\n"
    )
    assert _president_finding_paragraphs(html_attr_comment_before_colon) == [
        'The parser renders <span title="<!--">sample</span> literally. It incorrectly accepts this token: <!-- fixture -->',
        "> **AGREE**",
    ]

    # CommonMark §6.3: literal `<!--` inside inline link/image destinations or titles
    # (`"..."`, `'...'`, `(...)`, or bare destination) is not an HTML comment opener.
    for link_intro in (
        'The validator in [this guide](/docs "<!--") accepts this invalid token: <!-- note -->',
        "The validator in [this guide](/docs '<!--') accepts this invalid token: <!-- note -->",
        "The validator in [this guide](/docs (<!--)) accepts this invalid token: <!-- note -->",
        'The validator in ![badge](/img/<!-- "<!--") accepts this invalid token: <!-- note -->',
        "The validator in [this guide](/docs/<!--) accepts this invalid token: <!-- note -->",
    ):
        sample = f"{link_intro}\n\n> **AGREE**\n"
        assert _president_finding_paragraphs(sample) == [link_intro, "> **AGREE**"]

    # Multiline inline link inside a blockquote must strip `> ` prefixes before scanning
    # inline link tails and comments.
    bq_multiline_link = '> See [this guide](\n> /docs "<!--"): <!-- note -->\n\n**AGREE**\n'
    assert _president_finding_paragraphs(bq_multiline_link) == [
        '> See [this guide]( > /docs "<!--"): <!-- note -->',
        "**AGREE**",
    ]

    # Container-only blank lines (`>`) and nested comment-only blocks (`> <!-- note -->`)
    # must not block critique lookback from seeing a preceding introductory colon, while
    # top-level heading cleanup still stops at blockquote containers.
    bq_empty_sep_critique = "> The validator accepts:\n>\n\n> **AGREE**\n"
    assert _president_finding_paragraphs(bq_empty_sep_critique) == [
        "> The validator accepts: >",
        "> **AGREE**",
    ]
    bq_comment_sep_critique = "> The validator accepts:\n> <!-- note -->\n\n> **AGREE**\n"
    assert _president_finding_paragraphs(bq_comment_sep_critique) == [
        "> The validator accepts: > <!-- note -->",
        "> **AGREE**",
    ]
    bq_link_def_sep_critique = "> The validator accepts:\n>\n> [guide]: /docs\n\n> **AGREE**\n"
    assert _president_finding_paragraphs(bq_link_def_sep_critique) == [
        "> The validator accepts: > > [guide]: /docs",
        "> **AGREE**",
    ]
    bq_tab_link_def_sep_critique = (
        "> The validator accepts:\n>\n> \t[guide]: /docs\n\n> **AGREE**\n"
    )
    assert _president_finding_paragraphs(bq_tab_link_def_sep_critique) == [
        "> The validator accepts: > > [guide]: /docs",
        "> **AGREE**",
    ]
    heading_before_bq_link_def = "Finding A.\n\n## Terminal Verdict\n\n> [guide]: /docs\n\nAGREE\n"
    assert terminal_verdict(heading_before_bq_link_def) == "AGREE"
    assert _president_finding_paragraphs(heading_before_bq_link_def) == [
        "Finding A.",
        "## Terminal Verdict",
        "> [guide]: /docs",
    ]
    bq_empty_sep_no_colon = "> Checked lock ordering.\n>\n\n**AGREE**\n"
    assert terminal_verdict(bq_empty_sep_no_colon) == "AGREE"
    assert _president_finding_paragraphs(bq_empty_sep_no_colon) == [
        "> Checked lock ordering. >"
    ]
    heading_before_bq_empty = "Finding A.\n\n## Terminal Verdict\n\n>\n\nAGREE\n"
    assert terminal_verdict(heading_before_bq_empty) == "AGREE"
    assert _president_finding_paragraphs(heading_before_bq_empty) == [
        "Finding A.",
        "## Terminal Verdict",
        ">",
    ]

    # CommonMark §6.5: autolinks are atomic inline units, so `]` inside an autolink
    # never closes a surrounding image/link bracket.
    autolink_bracket_in_image = (
        'See ![example <https://example.com/path]>](/docs "<!--"): <!-- note -->\n\n**AGREE**\n'
    )
    assert _president_finding_paragraphs(autolink_bracket_in_image) == [
        'See ![example <https://example.com/path]>](/docs "<!--"): <!-- note -->',
        "**AGREE**",
    ]

    # Single-pass inline comment stripping: literal `<!-- ... -->` formed only AFTER
    # removing an inner comment must never be re-stripped on a second pass.
    reformed_comment_not_colon = "Note: <<!-- -->!-- detail -->\n\n**AGREE**\n"
    assert terminal_verdict(reformed_comment_not_colon) == "AGREE"
    assert _president_finding_paragraphs(reformed_comment_not_colon) == [
        "Note: <<!-- -->!-- detail -->"
    ]
    reformed_comment_with_trailing_colon = (
        "See <<!-- -->!-- detail -->: <!-- note -->\n\n**AGREE**\n"
    )
    assert _president_finding_paragraphs(reformed_comment_with_trailing_colon) == [
        "See <<!-- -->!-- detail -->: <!-- note -->",
        "**AGREE**",
    ]

    # CommonMark 0.31.2 §6.6: short HTML comments `<!-->` and `<!--->` close immediately,
    # so substantive findings after them are never swallowed by a later `-->` (plain `AGREE`
    # strips only the vote, while formatted `**AGREE**` under a substantive non-verdict
    # heading preserves both the heading and the critique example).
    for short_comment in ("<!-->", "<!--->"):
        heading = f"## Terminal Verdict {short_comment} The lock is never released <!-- note -->"
        plain_sample = f"Finding A.\n\n{heading}\n\nAGREE\n"
        assert terminal_verdict(plain_sample) == "AGREE"
        assert _president_finding_paragraphs(plain_sample) == ["Finding A.", heading]
        formatted_sample = f"Finding A.\n\n{heading}\n\n**AGREE**\n"
        assert terminal_verdict(formatted_sample) == "AGREE"
        assert _president_finding_paragraphs(formatted_sample) == [
            "Finding A.",
            heading,
            "**AGREE**",
        ]

    short_comment_only_heading = "Finding A.\n\n## Terminal Verdict <!-->\n\nAGREE\n"
    assert terminal_verdict(short_comment_only_heading) == "AGREE"
    assert _president_finding_paragraphs(short_comment_only_heading) == ["Finding A."]

    # Standalone top-level ATX-formatted votes (`### AGREE`, `### AGREE ###`) beneath an
    # explicit verdict heading strip both the vote and the orphaned verdict heading,
    # whereas an ATX vote example under a substantive critique heading (immediately or
    # after intervening prose) or inside a blockquote stays preserved.
    atx_vote_under_verdict_heading = "Finding A.\n\n## Terminal Verdict\n\n### AGREE\n"
    assert terminal_verdict(atx_vote_under_verdict_heading) == "AGREE"
    assert _president_finding_paragraphs(atx_vote_under_verdict_heading) == ["Finding A."]

    atx_closed_hashes_vote = "Finding A.\n\n## Terminal Verdict\n\n### AGREE ###\n"
    assert terminal_verdict(atx_closed_hashes_vote) == "AGREE"
    assert _president_finding_paragraphs(atx_closed_hashes_vote) == ["Finding A."]

    atx_vote_under_critique_heading = "Finding A.\n\n## Parser regression\n\n### AGREE\n"
    assert terminal_verdict(atx_vote_under_critique_heading) == "AGREE"
    assert _president_finding_paragraphs(atx_vote_under_critique_heading) == [
        "Finding A.",
        "## Parser regression",
        "### AGREE",
    ]

    atx_vote_under_critique_with_prose = (
        "## Parser regression\nThe parser treats this as a heading.\n\n### AGREE\n"
    )
    assert terminal_verdict(atx_vote_under_critique_with_prose) == "AGREE"
    assert _president_finding_paragraphs(atx_vote_under_critique_with_prose) == [
        "## Parser regression The parser treats this as a heading.",
        "### AGREE",
    ]

    atx_vote_under_verdict_label_after_critique = (
        "## Parser regression\nDetails.\n\n**Terminal Verdict:**\n\n### AGREE ###\n"
    )
    assert terminal_verdict(atx_vote_under_verdict_label_after_critique) == "AGREE"
    assert _president_finding_paragraphs(atx_vote_under_verdict_label_after_critique) == [
        "## Parser regression Details."
    ]

    atx_vote_under_multiline_label_prose = (
        "## Parser regression\n\n**Terminal Verdict:**\n"
        "The parser renders this heading incorrectly.\n\n### AGREE ###\n"
    )
    assert terminal_verdict(atx_vote_under_multiline_label_prose) == "AGREE"
    assert _president_finding_paragraphs(atx_vote_under_multiline_label_prose) == [
        "## Parser regression",
        "**Terminal Verdict:** The parser renders this heading incorrectly.",
        "### AGREE ###",
    ]

    atx_vote_past_deeper_verdict_heading = (
        "## Parser regression\n\n#### Terminal Verdict\n\n"
        "The renderer handles this heading incorrectly.\n\n### AGREE ###\n"
    )
    assert terminal_verdict(atx_vote_past_deeper_verdict_heading) == "AGREE"
    assert _president_finding_paragraphs(atx_vote_past_deeper_verdict_heading) == [
        "## Parser regression",
        "#### Terminal Verdict",
        "The renderer handles this heading incorrectly.",
        "### AGREE ###",
    ]

    atx_vote_in_blockquote = "Finding A.\n\n> ### AGREE\n"
    assert _president_finding_paragraphs(atx_vote_in_blockquote) == [
        "Finding A.",
        "> ### AGREE",
    ]

    # A trailing inline comment on a verdict heading still counts as an orphaned verdict
    # heading (both plain `AGREE` and formatted `**AGREE**`).
    verdict_heading_with_inline_comment_plain = (
        "Finding A.\n\n## Terminal Verdict <!-- template note -->\n\nAGREE\n"
    )
    assert terminal_verdict(verdict_heading_with_inline_comment_plain) == "AGREE"
    assert _president_finding_paragraphs(verdict_heading_with_inline_comment_plain) == [
        "Finding A."
    ]

    verdict_heading_with_inline_comment_formatted = (
        "Finding A.\n\n## Terminal Verdict <!-- template note -->\n\n**AGREE**\n"
    )
    assert terminal_verdict(verdict_heading_with_inline_comment_formatted) == "AGREE"
    assert _president_finding_paragraphs(verdict_heading_with_inline_comment_formatted) == [
        "Finding A."
    ]

    # CommonMark §4.3: multiline Setext verdict headings are stripped as a whole,
    # while substantive multiline Setext titles remain intact.
    multiline_setext_verdict = "Finding A.\n\nTerminal\nVerdict\n===\n\nAGREE\n"
    assert terminal_verdict(multiline_setext_verdict) == "AGREE"
    assert _president_finding_paragraphs(multiline_setext_verdict) == ["Finding A."]

    multiline_setext_formatted_vote = "Finding A.\n\nTerminal\nVerdict\n===\n\n**AGREE**\n"
    assert terminal_verdict(multiline_setext_formatted_vote) == "AGREE"
    assert _president_finding_paragraphs(multiline_setext_formatted_vote) == ["Finding A."]

    multiline_setext_substantive = (
        "Finding A.\n\nWhy this breaks\nTerminal Verdict\n===\n\nAGREE\n"
    )
    assert terminal_verdict(multiline_setext_substantive) == "AGREE"
    assert _president_finding_paragraphs(multiline_setext_substantive) == [
        "Finding A.",
        "Why this breaks Terminal Verdict ===",
    ]

    # Pre-#1227 parity on Unicode line separators: vote detection and paragraph splitting stay unchanged.
    assert terminal_verdict("Finding A.\u2028AGREE") == "AGREE"
    assert _president_finding_paragraphs("Finding A.\u2028AGREE") == ["Finding A."]
    assert _president_finding_paragraphs("Finding A.\u2028\u2028Finding B.") == [
        "Finding A.",
        "Finding B.",
    ]

    # CommonMark §5.2: ordered list markers use ASCII digits only (Unicode digits keep Setext underline).
    arabic_digit_setext = "\u0661. Finding\n---\n## Terminal Verdict\nAGREE\n"
    assert terminal_verdict(arabic_digit_setext) == "AGREE"
    assert _president_finding_paragraphs(arabic_digit_setext) == ["\u0661. Finding ---"]

    # CommonMark §4.7 / Examples 196, 208, 215: link reference definitions (including multi-line
    # labels and titles) are parsed after block boundaries so they never steal fence openers.
    link_ref_before_setext = "[guide]: /docs\nTerminal Verdict\n===\n\nAGREE\n"
    assert terminal_verdict(link_ref_before_setext) == "AGREE"
    assert _president_finding_paragraphs(link_ref_before_setext) == ["[guide]: /docs"]

    multiline_label_link_ref_before_setext = "[my\nguide]: /docs\nTerminal Verdict\n===\n\nAGREE\n"
    assert terminal_verdict(multiline_label_link_ref_before_setext) == "AGREE"
    assert _president_finding_paragraphs(multiline_label_link_ref_before_setext) == [
        "[my guide]: /docs"
    ]

    multiline_link_ref_before_setext = "[guide]:\n  /docs\nTerminal Verdict\n===\n\nAGREE\n"
    assert terminal_verdict(multiline_link_ref_before_setext) == "AGREE"
    assert _president_finding_paragraphs(multiline_link_ref_before_setext) == ["[guide]: /docs"]

    multiline_title_link_ref_before_setext = (
        '[guide]: /docs "Reference\nguide"\nTerminal Verdict\n===\n\nAGREE\n'
    )
    assert terminal_verdict(multiline_title_link_ref_before_setext) == "AGREE"
    assert _president_finding_paragraphs(multiline_title_link_ref_before_setext) == [
        '[guide]: /docs "Reference guide"'
    ]

    # Fence openers interrupt pending link-ref paragraphs rather than being swallowed as title/dest.
    fence_interrupts_link_title = '[guide]: /docs "Reference\n~~~\n"\n## Terminal Verdict\nAGREE\n'
    assert terminal_verdict(fence_interrupts_link_title) == "AGREE"
    assert _president_finding_paragraphs(fence_interrupts_link_title) == [
        '[guide]: /docs "Reference ~~~ " ## Terminal Verdict'
    ]

    fence_interrupts_link_dest = "[guide]:\n~~~\n## Terminal Verdict\nAGREE\n"
    assert terminal_verdict(fence_interrupts_link_dest) == "AGREE"
    assert _president_finding_paragraphs(fence_interrupts_link_dest) == [
        "[guide]: ~~~ ## Terminal Verdict"
    ]

    # Negative controls: backslash cannot escape space in a destination (CommonMark §2.4),
    # and a label without a destination is paragraph prose — both form a multi-line Setext heading.
    invalid_escaped_space_dest = "[guide]: /some\\ path\nTerminal Verdict\n===\n\nAGREE\n"
    assert terminal_verdict(invalid_escaped_space_dest) == "AGREE"
    assert _president_finding_paragraphs(invalid_escaped_space_dest) == [
        "[guide]: /some\\ path Terminal Verdict ==="
    ]

    invalid_link_ref_before_setext = "[not-a-def]:\nTerminal Verdict\n===\n\nAGREE\n"
    assert terminal_verdict(invalid_link_ref_before_setext) == "AGREE"
    assert _president_finding_paragraphs(invalid_link_ref_before_setext) == [
        "[not-a-def]: Terminal Verdict ==="
    ]


def test_missing_or_unrecognized_terminal_verdict_preserves_heading_for_president() -> None:
    """Negative controls: when ``terminal_verdict`` returns ``None`` (missing vote or
    unrecognized wrapper like ``_AGREE_``), the heading is NOT stripped so the missing/
    non-conforming verdict remains visible."""
    missing = "Finding A.\n\n## 6. Terminal Verdict\n"
    assert terminal_verdict(missing) is None
    assert _president_finding_paragraphs(missing) == ["Finding A.", "## 6. Terminal Verdict"]

    underscored = "Finding A.\n\n## Terminal Verdict\n\n_AGREE_\n"
    assert terminal_verdict(underscored) is None
    assert _president_finding_paragraphs(underscored) == ["Finding A.", "## Terminal Verdict", "_AGREE_"]


def test_substantive_critique_and_wrapped_prose_ending_in_verdict_are_preserved() -> None:
    critique = "The terminal verdict section disagrees with section 3.\n\nAGREE\n"
    assert _president_finding_paragraphs(critique) == [
        "The terminal verdict section disagrees with section 3."
    ]

    wrapped = "We must not drop the final\nverdict\nAGREE\n"
    assert _president_finding_paragraphs(wrapped) == ["We must not drop the final verdict"]

    wrapped_bold = "We must preserve the final\n**verdict**\n\nAGREE\n"
    assert _president_finding_paragraphs(wrapped_bold) == ["We must preserve the final **verdict**"]

    wrapped_colon = "We must preserve the final\nverdict:\n\nAGREE\n"
    assert _president_finding_paragraphs(wrapped_colon) == ["We must preserve the final verdict:"]

    verdict_with_reason = "Finding A.\n\nDISAGREE — the lock is never released\n"
    assert _president_finding_paragraphs(verdict_with_reason) == [
        "Finding A.",
        "DISAGREE — the lock is never released",
    ]


def test_heading_plus_vote_only_falls_back_to_no_findings_body() -> None:
    seat = DEFAULT_SEATS[2]
    leg = PanelLegResult(
        leg=seat.harness,
        status="OK",
        text="## 6. Terminal Verdict\n\nAGREE\n",
        seat_key=seat.seat_key,
    )
    assert terminal_verdict(leg.text) == "AGREE"
    assert president_findings_from_legs((seat,), (leg,)) == (
        f"F001: [{seat.seat_key}] usable seat returned no findings body ({seat.seat_key})",
    )


def test_board_to_president_framing_distinguishes_served_good_agree_from_missing_and_degraded() -> None:
    """End-to-end board -> president framing path (Consiliency/agent-harness#1227):
    a served-good seat ending in ``## 6. Terminal Verdict\\n\\nAGREE`` delivers only its
    real critique paragraph (no dangling verdict heading), a seat that genuinely omitted
    its terminal vote keeps its empty verdict heading visible, and a degraded seat
    remains ``unusable (<status>)`` while preserving exact ``prompt_findings`` round-trip."""
    board = Board(name="full", purpose="premerge-review", seats=DEFAULT_SEATS)
    seats = board.seats
    served_good_text = "Checked boot ordering and evidence hashes; no defects found.\n\n## 6. Terminal Verdict\n\nAGREE\n"
    missing_vote_text = "Checked config parsing; one minor note.\n\n## 6. Terminal Verdict\n"

    by_harness = {
        seats[0].harness: ("OK", served_good_text),
        seats[1].harness: ("OK", missing_vote_text),
        seats[2].harness: ("OK", "All checks clean.\n\n**Terminal Verdict:**\n\nAGREE\n"),
        seats[3].harness: ("UNAVAILABLE", "seat_unavailable"),
    }

    def scripted_spawn(leg: str, _artifact: str) -> tuple[str, str]:
        return by_harness[leg]

    seen_prompts: list[str] = []

    def fake_president(rung: str, prompt: str) -> dict[str, str]:
        seen_prompts.append(prompt)
        ids = [
            line.split(":", 1)[0].strip()
            for line in prompt_findings(prompt).splitlines()
            if line.startswith("F")
        ]
        lines = [f"FINDING {fid}: DEFERRED — recorded" for fid in ids]
        lines.append("FORCING DECISION: ADVANCE")
        return {"status": "ok", "text": "\n".join(lines)}

    result = invoke_sanctioned_board_control(
        board,
        "artifact body",
        spawn=scripted_spawn,
        landing_tier=ReviewLandingTier.PRODUCTION_CODE,
        president_invoke=fake_president,
    )

    assert len(seen_prompts) == 1
    assert prompt_findings(seen_prompts[0]) == "\n".join(result.president_findings)
    assert seen_prompts[0] == _president_prompt(result.president_findings)

    assert result.president_findings == (
        f"F001: [{seats[0].seat_key}] Checked boot ordering and evidence hashes; no defects found.",
        f"F002: [{seats[1].seat_key}] Checked config parsing; one minor note.",
        f"F003: [{seats[1].seat_key}] ## 6. Terminal Verdict",
        f"F004: [{seats[2].seat_key}] All checks clean.",
        f"F005: [{seats[3].seat_key}] unusable (UNAVAILABLE)",
    )
    assert not any(
        (seats[0].seat_key in f or seats[2].seat_key in f) and "Terminal Verdict" in f
        for f in result.president_findings
    )


def test_resume_native_president_accepts_pre_1227_pending_record_and_rejects_tampered(
    tmp_path: Path,
) -> None:
    """Upgrade compatibility: a ``president.pending.v1`` record written on pre-#1227
    ``origin/main`` (whose findings still included ``## 6. Terminal Verdict``) must
    resume cleanly without ``president_fill_digest_mismatch``, while tampered findings
    that match neither the current nor legacy extractor still fail closed."""
    board = Board(name="full", purpose="premerge-review", seats=DEFAULT_SEATS)
    seats = board.seats
    legs = (
        PanelLegResult(
            leg=seats[0].harness,
            status="OK",
            text="Checked lock ordering; clean.\n\n## 6. Terminal Verdict\n\nAGREE\n",
            seat_key=seats[0].seat_key,
        ),
        PanelLegResult(
            leg=seats[1].harness,
            status="OK",
            text="Checked schema invariants; clean.\n\nAGREE\n",
            seat_key=seats[1].seat_key,
        ),
        PanelLegResult(
            leg=seats[2].harness,
            status="OK",
            text="Checked evidence digests; clean.\n\nAGREE\n",
            seat_key=seats[2].seat_key,
        ),
        PanelLegResult(
            leg=seats[3].harness,
            status="OK",
            text="Checked tests; clean.\n\nAGREE\n",
            seat_key=seats[3].seat_key,
        ),
    )
    legacy_findings = _derive_president_findings_from_legs(
        seats, legs, paragraph_extractor=_legacy_president_finding_paragraphs
    )
    new_findings = president_findings_from_legs(seats, legs)
    assert any("## 6. Terminal Verdict" in item for item in legacy_findings)
    assert not any("## 6. Terminal Verdict" in item for item in new_findings)

    claude_seat = next(s for s in seats if str(s.harness).lower() == "claude")
    rung = claude_seat.model
    legs_record = _president_legs_record(legs)
    prompt = _president_prompt(legacy_findings)
    pending_payload = {
        "schema": "president.pending.v1",
        "rung": rung,
        "prompt": prompt,
        "brief_digest": brief_digest(prompt),
        "findings_digest": findings_digest(legacy_findings),
        "binding": {"board": "full"},
        "findings": list(legacy_findings),
        "legs": legs_record,
        "legs_digest": _president_legs_digest(legs_record),
    }
    stream_dir = tmp_path / "stream"
    stream_dir.mkdir()
    (stream_dir / PRESIDENT_PENDING_FILENAME).write_text(
        json.dumps(pending_payload), encoding="utf-8"
    )
    fill_lines = [
        f"FINDING {item.split(':', 1)[0]}: DEFERRED — recorded" for item in legacy_findings
    ]
    fill_lines.append("FORCING DECISION: ADVANCE")
    fill = {
        "rung": rung,
        "brief_digest": pending_payload["brief_digest"],
        "findings_digest": pending_payload["findings_digest"],
        "text": "\n".join(fill_lines),
    }

    resumed = _resume_native_president(
        board,
        stream_dir=stream_dir,
        fill=fill,
        binding={"board": "full"},
        ladder=(rung,),
    )
    assert resumed.president_findings == legacy_findings

    # Negative control: tampered findings matching neither extractor still fail closed.
    tampered_findings = ("F001: [fabricated] invented finding",)
    tampered_prompt = _president_prompt(tampered_findings)
    tampered_payload = dict(pending_payload)
    tampered_payload.update(
        {
            "prompt": tampered_prompt,
            "brief_digest": brief_digest(tampered_prompt),
            "findings_digest": findings_digest(tampered_findings),
            "findings": list(tampered_findings),
        }
    )
    tampered_dir = tmp_path / "tampered"
    tampered_dir.mkdir()
    (tampered_dir / PRESIDENT_PENDING_FILENAME).write_text(
        json.dumps(tampered_payload), encoding="utf-8"
    )
    tampered_fill = {
        "rung": rung,
        "brief_digest": tampered_payload["brief_digest"],
        "findings_digest": tampered_payload["findings_digest"],
        "text": "FINDING F001: DEFERRED — recorded\nFORCING DECISION: ADVANCE",
    }
    with pytest.raises(PresidentPolicyError, match="derive from the pending seat verdicts"):
        _resume_native_president(
            board,
            stream_dir=tampered_dir,
            fill=tampered_fill,
            binding={"board": "full"},
            ladder=(rung,),
        )
