import CoreGraphics
import Testing
@testable import Meridian

@Test func savedWidthIsKeptWhenItFits() {
    #expect(SidePanelWidth.resolve(preferred: 350, range: 218...410, available: 1200, mainMinWidth: 260) == 350)
}

@Test func savedWidthIsClampedToEachPanelsRange() {
    #expect(SidePanelWidth.resolve(preferred: 400, range: 250...340, available: 1200, mainMinWidth: 380) == 340)
    #expect(SidePanelWidth.resolve(preferred: 120, range: 218...410, available: 1200, mainMinWidth: 260) == 218)
}

@Test func narrowWindowShrinksThePanelButNotBelowItsMinimum() {
    #expect(SidePanelWidth.resolve(preferred: 400, range: 218...410, available: 600, mainMinWidth: 260)
            == 600 - 260 - SidePanelWidth.handle)
    #expect(SidePanelWidth.resolve(preferred: 400, range: 218...410, available: 400, mainMinWidth: 260) == 218)
}

@Test func unmeasuredContainerDoesNotLimitTheWidth() {
    #expect(SidePanelWidth.resolve(preferred: 400, range: 218...410, available: 0, mainMinWidth: 260) == 400)
}
