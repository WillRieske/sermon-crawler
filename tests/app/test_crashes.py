from sermon_crawler.app.crashes import crashes_of, sole_crash


def test_a_plain_exception_is_its_own_crash() -> None:
    boom = RuntimeError("boom")
    assert crashes_of(boom) == [boom]
    assert sole_crash(boom) is boom


def test_a_group_yields_every_leaf_in_order_through_nested_groups() -> None:
    a, b, c = RuntimeError("a"), ValueError("b"), OSError("c")
    group = ExceptionGroup("outer", [a, ExceptionGroup("inner", [b, c])])
    assert crashes_of(group) == [a, b, c]


def test_groups_that_wrap_one_exception_unwrap_to_it() -> None:
    boom = RuntimeError("boom")
    assert sole_crash(ExceptionGroup("g", [ExceptionGroup("h", [boom])])) is boom


def test_a_group_of_several_stays_a_group() -> None:
    group = ExceptionGroup("g", [RuntimeError("a"), ValueError("b")])
    assert sole_crash(group) is group


def test_nested_groups_are_flattened_to_their_leaves() -> None:
    a, b, c = ValueError("a"), OSError("b"), RuntimeError("c")
    group = ExceptionGroup("outer", [a, ExceptionGroup("inner", [b, c])])
    assert crashes_of(group) == [a, b, c]
