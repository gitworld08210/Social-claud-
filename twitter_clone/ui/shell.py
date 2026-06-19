"""UI Shell responsive layout model.

This module implements the framework-agnostic *layout selection logic* for the
legacy-Twitter UI Shell. Because the client core is pure Python (there is no
browser DOM here), the responsive behavior is modeled as plain data and pure
functions that a concrete view layer (e.g. a web SPA) binds to.

Requirements covered (see ``requirements.md`` Requirement 1):

* **1.1** At or above the wide-layout breakpoint, render a three-column
  structure: left navigation, center content, right sidebar.
* **1.2** Below the breakpoint, render a single center column plus a
  bottom-tab navigation bar.
* **1.3** When the viewport width crosses the breakpoint, switch layouts and
  enforce that regions excluded from the selected layout are hidden.
* **1.4** Render only content supplied by feature controllers; the shell never
  fabricates content of its own.

Design notes:

* :func:`select_layout` is a pure function mapping a viewport width to a
  :class:`LayoutMode` using the breakpoint rule.
* :class:`UiShell` holds the current layout plus per-:class:`Region` content
  slots assigned by controllers. Visibility is derived solely from the layout,
  so crossing the breakpoint deterministically hides excluded regions.
* Content slots store *providers* (callables) supplied by controllers. The
  shell only ever returns what a provider yields for a *visible* region, so it
  cannot display fabricated or hidden content.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from enum import Enum, unique

#: Default wide-layout breakpoint in CSS pixels. At or above this width the
#: shell uses the three-column desktop layout; below it the mobile layout.
DEFAULT_WIDE_BREAKPOINT: int = 1024

#: A controller-supplied content provider. The shell treats the returned value
#: as opaque -- it is whatever the concrete view layer renders for a region.
ContentProvider = Callable[[], object]


@unique
class LayoutMode(Enum):
    """The two responsive layouts of the legacy-Twitter shell."""

    #: Wide viewports: left nav + center content + right sidebar.
    THREE_COLUMN = "three_column"
    #: Narrow viewports: single center column + bottom-tab navigation bar.
    MOBILE_BOTTOM_TAB = "mobile_bottom_tab"


@unique
class Region(Enum):
    """A slot in the shell into which a controller may inject content.

    ``LEFT_NAV``, ``CENTER`` and ``RIGHT_SIDEBAR`` are the three *columns*;
    ``BOTTOM_TAB_NAV`` is the mobile-only navigation bar.
    """

    LEFT_NAV = "left_nav"
    CENTER = "center"
    RIGHT_SIDEBAR = "right_sidebar"
    BOTTOM_TAB_NAV = "bottom_tab_nav"


#: The column regions (the three-column structure of the legacy desktop UI).
COLUMN_REGIONS: frozenset[Region] = frozenset(
    {Region.LEFT_NAV, Region.CENTER, Region.RIGHT_SIDEBAR}
)

#: Which regions are visible in each layout. This single source of truth is
#: what makes layout switching (Req 1.3) deterministic: any region NOT in the
#: selected layout's set is hidden.
_LAYOUT_VISIBLE_REGIONS: Mapping[LayoutMode, frozenset[Region]] = {
    # Req 1.1: three columns, no bottom-tab bar.
    LayoutMode.THREE_COLUMN: frozenset(
        {Region.LEFT_NAV, Region.CENTER, Region.RIGHT_SIDEBAR}
    ),
    # Req 1.2: only the center column plus the bottom-tab nav bar.
    LayoutMode.MOBILE_BOTTOM_TAB: frozenset({Region.CENTER, Region.BOTTOM_TAB_NAV}),
}


def select_layout(
    viewport_width: int, breakpoint: int = DEFAULT_WIDE_BREAKPOINT
) -> LayoutMode:
    """Select the layout for a viewport width using the breakpoint rule.

    Args:
        viewport_width: The current viewport width.
        breakpoint: The wide-layout breakpoint. At or above this width the
            three-column layout is selected; strictly below it the mobile
            bottom-tab layout is selected.

    Returns:
        :attr:`LayoutMode.THREE_COLUMN` when ``viewport_width >= breakpoint``
        (Req 1.1), otherwise :attr:`LayoutMode.MOBILE_BOTTOM_TAB` (Req 1.2).
    """
    if viewport_width >= breakpoint:
        return LayoutMode.THREE_COLUMN
    return LayoutMode.MOBILE_BOTTOM_TAB


def visible_regions_for(layout: LayoutMode) -> frozenset[Region]:
    """Return the set of regions that are visible in ``layout``."""
    return _LAYOUT_VISIBLE_REGIONS[layout]


class UiShell:
    """Stateful responsive shell that controllers bind content into.

    The shell tracks the current viewport width and derives the layout (and
    thus region visibility) from it. Controllers assign content *providers* to
    regions; the shell renders only the providers of currently visible regions,
    never fabricating content of its own (Req 1.4).
    """

    def __init__(
        self,
        viewport_width: int,
        breakpoint: int = DEFAULT_WIDE_BREAKPOINT,
    ) -> None:
        """Create a shell sized to ``viewport_width``.

        Args:
            viewport_width: The initial viewport width.
            breakpoint: The wide-layout breakpoint used by all subsequent
                viewport changes.
        """
        self._breakpoint = breakpoint
        self._viewport_width = viewport_width
        self._layout = select_layout(viewport_width, breakpoint)
        self._slots: dict[Region, ContentProvider] = {}

    @property
    def breakpoint(self) -> int:
        """The wide-layout breakpoint this shell uses."""
        return self._breakpoint

    @property
    def viewport_width(self) -> int:
        """The most recently observed viewport width."""
        return self._viewport_width

    @property
    def layout(self) -> LayoutMode:
        """The currently selected :class:`LayoutMode`."""
        return self._layout

    def on_viewport_change(self, viewport_width: int) -> LayoutMode:
        """Recompute the layout after a viewport resize.

        Recomputing visibility from the (possibly new) layout enforces Req 1.3:
        regions excluded from the selected layout become hidden, and previously
        hidden regions become visible, purely as a function of width.

        Args:
            viewport_width: The new viewport width.

        Returns:
            The :class:`LayoutMode` in effect after the change.
        """
        self._viewport_width = viewport_width
        self._layout = select_layout(viewport_width, self._breakpoint)
        return self._layout

    def visible_regions(self) -> frozenset[Region]:
        """Return every region visible in the current layout."""
        return _LAYOUT_VISIBLE_REGIONS[self._layout]

    def visible_columns(self) -> frozenset[Region]:
        """Return the visible *column* regions in the current layout.

        Three-column layout exposes all three columns; the mobile layout
        exposes only :attr:`Region.CENTER`.
        """
        return self.visible_regions() & COLUMN_REGIONS

    def is_region_visible(self, region: Region) -> bool:
        """Return whether ``region`` is visible in the current layout."""
        return region in _LAYOUT_VISIBLE_REGIONS[self._layout]

    def is_column_visible(self, column: Region) -> bool:
        """Return whether the column ``column`` is currently visible.

        Args:
            column: One of the column regions (:data:`COLUMN_REGIONS`).

        Raises:
            ValueError: If ``column`` is not a column region.
        """
        if column not in COLUMN_REGIONS:
            raise ValueError(f"{column!r} is not a column region")
        return self.is_region_visible(column)

    @property
    def bottom_tab_visible(self) -> bool:
        """Whether the bottom-tab navigation bar is visible (mobile only)."""
        return self.is_region_visible(Region.BOTTOM_TAB_NAV)

    def set_slot_content(self, region: Region, content_provider: ContentProvider) -> None:
        """Assign a controller-supplied content provider to ``region``.

        The provider is invoked lazily by :meth:`render`, and only when its
        region is visible. The shell stores the provider verbatim and never
        substitutes content of its own (Req 1.4).
        """
        self._slots[region] = content_provider

    def clear_slot_content(self, region: Region) -> None:
        """Remove any content provider assigned to ``region`` (no-op if unset)."""
        self._slots.pop(region, None)

    def has_slot_content(self, region: Region) -> bool:
        """Return whether a content provider is assigned to ``region``."""
        return region in self._slots

    def render(self) -> dict[Region, object]:
        """Render the content of every visible region with an assigned provider.

        Returns a mapping from each visible region that has a controller-supplied
        provider to the value that provider yields. Hidden regions are excluded
        (Req 1.3) and regions without a provider are omitted entirely -- the
        shell contributes no content of its own (Req 1.4).
        """
        rendered: dict[Region, object] = {}
        for region in self.visible_regions():
            provider = self._slots.get(region)
            if provider is not None:
                rendered[region] = provider()
        return rendered
