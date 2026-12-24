@testable import Meridian

/// A state word as the rows carry it, for tests that build rows from words.
func stateWord(_ word: String) -> AgentState { AgentState(word: word) }

/// A review status as the rows carry it.
func reviewWord(_ word: String) -> ReviewStatus { ReviewStatus(word: word) }
