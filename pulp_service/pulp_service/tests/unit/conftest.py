"""Fixtures shared by the unit tests."""

import pytest


@pytest.fixture(autouse=True)
def _reset_pulpcore_request_context():
    """Reset pulpcore's request-scoped ContextVars after every test.

    pulpcore's DomainMiddleware sets the current-user and current-domain
    ContextVars on every request but never resets them, so a Django test Client
    request leaks its user and domain into the rest of the process. pulpcore's
    after_create hooks (AutoAddObjPermsMixin.add_roles_for_object_creator) then
    assign object-level owner roles on every ORM object creation -- Domain,
    content guards, groups -- to that stale user: a user whose row was rolled
    back with the previous test's transaction. The UserRole rows referencing it
    dangle and fail Django's deferred-FK teardown check. Resetting both vars
    makes the hooks see no current user and skip the assignments silently.
    """
    yield
    from pulpcore.app.util import set_current_user, set_domain

    set_current_user(None)
    set_domain(None)


@pytest.fixture(autouse=True)
def _report_dangling_userroles(request):
    """Fail with row details when a UserRole references a missing user (PULP-3048).

    Regression guard for the leaked-ContextVar bug above: Django's teardown
    constraint check reports only the missing user id, so re-report the offending
    rows with their role/scope fields, which identify the inserting code path
    (per-object owner-role hooks vs the user-creation signal vs a test body).
    Silent when clean.
    """
    if not request.node.get_closest_marker("django_db"):
        yield
        return

    # Requesting pytest-django's private db helper *from inside this fixture*
    # makes our teardown run before the test transaction is rolled back and
    # constraint-checked. Private name; revisit on pytest-django upgrades.
    request.getfixturevalue("_django_db_helper")
    yield

    from django.contrib.auth.models import User

    from pulpcore.app.models.role import UserRole

    # _base_manager: unfiltered by the current domain, unlike objects.
    dangling = list(UserRole._base_manager.exclude(user_id__in=User.objects.values_list("pk", flat=True))[:10])
    if dangling:
        details = "\n".join(
            f"DANGLING UserRole pk={row.pk} user_id={row.user_id} role_id={row.role_id} "
            f"domain_id={row.domain_id} content_type_id={row.content_type_id} "
            f"object_id={row.object_id} pulp_domain_id={row.pulp_domain_id}"
            for row in dangling
        )
        raise AssertionError("UserRole rows whose user is missing from the test transaction:\n" + details)
