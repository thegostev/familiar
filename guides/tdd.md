# TDD

Use this when the Ticket describes a behaviour that can be tested.

1. Write one failing test for the next behaviour, from the Ticket's acceptance criteria.
   Run it. It must fail for the expected reason, not a typo or an import error.
2. Write the smallest production change that makes it pass. Run it again.
3. Refactor while the tests stay green: remove duplication, rename, split.
4. Repeat for the next behaviour.

Keep each cycle small enough to review. A test that cannot fail is not a test.
Do not write all tests first and then all code; the feedback disappears.

When the repo has no test framework, do not add one unless the Ticket asks. Test the
smallest pure function through the existing tooling, or record an assumption.
