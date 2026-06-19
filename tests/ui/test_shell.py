"""Unit + property tests for the responsive UI Shell layout model.

Covers the shell's responsive layout selection (design Requirement 1):

* **1.1** At/above the wide breakpoint -> three-column layout
  (left nav, center, right sidebar).
* **1.2** Below the breakpoint -> single center column + bottom-tab nav.
* **1.3** Crossing the breakpoint switches layouts and hides regions excluded
  from the selected layout.
* **1.4** ``render()`` returns only content supplied for *visible* regions; a
  provider on a hidden region is never invoked.

Validates: Requirements 1.3
"""

from __future__ import annotations

from hypothesis import given
from hypothesis import strategies as st

from twitter_clone.ui.shell import (
    COLUMN_REGIONS,
    DEFAULT_WIDE_BREAKPOINT,
    LayoutMode,
    Region,
    UiShell,
    select_layout,
)

# --- Strategies ------------------------------------------------------------

# Viewport widths and breakpoints span a wide range around the default
# breakpoint so generated cases land on both sides of (and exactly on) it.
_WIDTHS = st.integers(min_value=0, max_value=8192)
_BREAKPOINTS = st.integers(min_value=1, max_value=8192)


# --- Unit tests ------------------------------------------------------------


class TestSelectLayout:
    """Breakpoint rule for :func:`select_layout` (Req 1.1 / 1.2)."""

    def test_at_breakpoint_is_three_column(self) -> None:
        assert select_layout(1024, 1024) is LayoutMode.THREE_COLUMN

    def test_above_breakpoint_is_three_column(self) -> None:
        assert select_layout(1280, 1024) is LayoutMode.THREE_COLUMN

    def test_below_breakpoint_is_mobile(self) -> None:
        assert select_layout(1023, 1024) is LayoutMode.MOBILE_BOTTOM_TAB

    def test_default_breakpoint_used_when_omitted(self) -> None:
        assert select_layout(DEFAULT_WIDE_BREAKPOINT) is LayoutMode.THREE_COLUMN
        assert select_layout(DEFAULT_WIDE_BREAKPOINT - 1) is LayoutMode.MOBILE_BOTTOM_TAB


class TestShellVisibilityWide:
    """Three-column layout visibility (Req 1.1)."""

    def test_all_columns_visible_and_bottom_tab_hidden(self) -> None:
        shell = UiShell(viewport_width=1440, breakpoint=1024)
        assert shell.layout is LayoutMode.THREE_COLUMN
        assert shell.is_column_visible(Region.LEFT_NAV)
        assert shell.is_column_visible(Region.CENTER)
        assert shell.is_column_visible(Region.RIGHT_SIDEBAR)
        assert shell.bottom_tab_visible is False
        assert shell.visible_columns() == COLUMN_REGIONS


class TestShellVisibilityMobile:
    """Mobile bottom-tab layout visibility (Req 1.2)."""

    def test_only_center_visible_and_bottom_tab_shown(self) -> None:
        shell = UiShell(viewport_width=375, breakpoint=1024)
        assert shell.layout is LayoutMode.MOBILE_BOTTOM_TAB
        assert shell.is_column_visible(Region.CENTER)
        assert shell.is_column_visible(Region.LEFT_NAV) is False
        assert shell.is_column_visible(Region.RIGHT_SIDEBAR) is False
        assert shell.bottom_tab_visible is True
        assert shell.visible_columns() == frozenset({Region.CENTER})


class TestRenderVisibilityOnly:
    """``render()`` only invokes providers of visible regions (Req 1.3 / 1.4)."""

    def test_hidden_region_provider_not_invoked(self) -> None:
        shell = UiShell(viewport_width=375, breakpoint=1024)  # mobile
        invoked: set[Region] = set()

        def make_provider(region: Region) -> object:
            def provider() -> str:
                invoked.add(region)
                return f"content:{region.value}"

            return provider

        for region in Region:
            shell.set_slot_content(region, make_provider(region))

        rendered = shell.render()

        # Only the CENTER and BOTTOM_TAB_NAV regions are visible in mobile.
        assert set(rendered) == {Region.CENTER, Region.BOTTOM_TAB_NAV}
        # Providers for hidden regions (LEFT_NAV, RIGHT_SIDEBAR) never ran.
        assert invoked == {Region.CENTER, Region.BOTTOM_TAB_NAV}
        assert Region.LEFT_NAV not in invoked
        assert Region.RIGHT_SIDEBAR not in invoked
        assert rendered[Region.CENTER] == "content:center"

    def test_visible_region_without_provider_is_omitted(self) -> None:
        shell = UiShell(viewport_width=1440, breakpoint=1024)  # three-column
        shell.set_slot_content(Region.CENTER, lambda: "feed")
        # LEFT_NAV / RIGHT_SIDEBAR visible but have no provider -> omitted.
        rendered = shell.render()
        assert rendered == {Region.CENTER: "feed"}


# --- Property test ---------------------------------------------------------


class TestResponsiveLayoutSelectionProperty:
    """Feature: twitter-clone-social-platform, Property 20: Responsive layout selection.

    Validates: Requirements 1.3
    """

    @given(width=_WIDTHS, breakpoint=_BREAKPOINTS)
    def test_layout_and_visibility_match_breakpoint_rule(
        self, width: int, breakpoint: int
    ) -> None:
        """Feature: twitter-clone-social-platform, Property 20: Responsive layout selection.

        For any viewport width and breakpoint:
        * ``select_layout`` returns THREE_COLUMN iff ``width >= breakpoint``.
        * In THREE_COLUMN all three columns are visible and the bottom-tab nav
          is hidden; in MOBILE_BOTTOM_TAB only CENTER is visible (LEFT_NAV and
          RIGHT_SIDEBAR hidden) and the bottom-tab nav is visible.
        * ``visible_columns()`` == COLUMN_REGIONS (wide) / {CENTER} (mobile).

        Validates: Requirements 1.3
        """
        expected_wide = width >= breakpoint
        layout = select_layout(width, breakpoint)
        assert (layout is LayoutMode.THREE_COLUMN) is expected_wide
        assert (layout is LayoutMode.MOBILE_BOTTOM_TAB) is (not expected_wide)

        shell = UiShell(viewport_width=0, breakpoint=breakpoint)
        result_layout = shell.on_viewport_change(width)
        assert result_layout is layout
        assert shell.layout is layout

        if expected_wide:
            assert shell.is_column_visible(Region.LEFT_NAV)
            assert shell.is_column_visible(Region.CENTER)
            assert shell.is_column_visible(Region.RIGHT_SIDEBAR)
            assert shell.bottom_tab_visible is False
            assert shell.visible_columns() == COLUMN_REGIONS
        else:
            assert shell.is_column_visible(Region.CENTER)
            assert shell.is_column_visible(Region.LEFT_NAV) is False
            assert shell.is_column_visible(Region.RIGHT_SIDEBAR) is False
            assert shell.bottom_tab_visible is True
            assert shell.visible_columns() == frozenset({Region.CENTER})

    @given(
        breakpoint=_BREAKPOINTS,
        delta=st.integers(min_value=1, max_value=4096),
        offset=st.integers(min_value=0, max_value=4096),
    )
    def test_crossing_breakpoint_toggles_visibility_deterministically(
        self, breakpoint: int, delta: int, offset: int
    ) -> None:
        """Feature: twitter-clone-social-platform, Property 20: Responsive layout selection.

        Crossing the breakpoint back and forth toggles region visibility
        deterministically: excluded columns are hidden each time, regardless of
        history.

        Validates: Requirements 1.3
        """
        wide_width = breakpoint + offset  # >= breakpoint -> three-column
        narrow_width = breakpoint - delta  # < breakpoint -> mobile

        shell = UiShell(viewport_width=wide_width, breakpoint=breakpoint)

        # Toggle several times; the resulting state must depend only on width.
        for _ in range(3):
            shell.on_viewport_change(narrow_width)
            assert shell.layout is LayoutMode.MOBILE_BOTTOM_TAB
            assert shell.visible_columns() == frozenset({Region.CENTER})
            assert shell.is_column_visible(Region.LEFT_NAV) is False
            assert shell.is_column_visible(Region.RIGHT_SIDEBAR) is False
            assert shell.bottom_tab_visible is True

            shell.on_viewport_change(wide_width)
            assert shell.layout is LayoutMode.THREE_COLUMN
            assert shell.visible_columns() == COLUMN_REGIONS
            assert shell.is_column_visible(Region.LEFT_NAV)
            assert shell.is_column_visible(Region.RIGHT_SIDEBAR)
            assert shell.bottom_tab_visible is False

    @given(width=_WIDTHS, breakpoint=_BREAKPOINTS)
    def test_render_only_returns_visible_regions_with_providers(
        self, width: int, breakpoint: int
    ) -> None:
        """Feature: twitter-clone-social-platform, Property 20: Responsive layout selection.

        ``render()`` returns content only for visible regions that have an
        assigned provider; providers on hidden regions are never invoked.

        Validates: Requirements 1.3
        """
        shell = UiShell(viewport_width=width, breakpoint=breakpoint)
        invoked: set[Region] = set()

        def make_provider(region: Region) -> object:
            def provider() -> Region:
                invoked.add(region)
                return region

            return provider

        for region in Region:
            shell.set_slot_content(region, make_provider(region))

        rendered = shell.render()
        visible = shell.visible_regions()

        # Rendered keys are exactly the visible regions (every region has a
        # provider here), and only visible providers were invoked.
        assert set(rendered) == set(visible)
        assert invoked == set(visible)
        # No hidden region leaked into the output or was invoked.
        for region in Region:
            if region not in visible:
                assert region not in rendered
                assert region not in invoked
