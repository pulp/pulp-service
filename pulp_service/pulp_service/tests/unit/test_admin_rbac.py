"""Unit tests for the role-based Django admin (``pulp_service.app.admin``).

These drive the admin ``ModelAdmin`` classes, forms, and pages directly against a
transactional test database (no live stack): a ``RequestFactory`` request for the
RBAC scoping of the domain and role changelists, the admin forms for scope
validation, and a ``Client`` for the User/Group/Domain page rendering.
"""

from uuid import uuid4

import pytest
from django.contrib.admin.widgets import AutocompleteSelect
from django.contrib.auth.models import User
from django.contrib.contenttypes.models import ContentType
from django.test import Client, RequestFactory
from django.urls import reverse

from pulpcore.app.models.role import GroupRole, Role, UserRole
from pulpcore.plugin.models import Domain, Group
from pulpcore.plugin.util import assign_role

from pulp_service.app.admin import (
    ContentTypeAdmin,
    DomainAdmin,
    GroupRoleAdmin,
    PulpAutocompleteJsonView,
    PulpUserAdmin,
    RoleAdmin,
    UserRoleAdmin,
    UserRoleAdminForm,
    admin_site,
)

pytestmark = pytest.mark.django_db

factory = RequestFactory()


def _request(user):
    request = factory.get("/")
    request.user = user
    return request


def _domain(name):
    """Minimal Domain for scoping tests. ``objects.create`` skips ``full_clean``,
    so only the storage fields need valid values; nothing touches the filesystem."""
    return Domain.objects.create(
        name=name,
        storage_class="pulpcore.app.models.storage.FileSystem",
        storage_settings={"MEDIA_ROOT": "/var/lib/pulp/media/", "location": "/var/lib/pulp/media/"},
    )


def test_grouprole_admin_scoped_to_membership():
    """GroupRoleAdmin shows a non-superuser only the role assignments of groups
    they belong to; a user outside the group must not see them, and superusers
    see all. Mirrors the UserRole scoping already covered for the per-user case.
    """
    suffix = uuid4().hex[:10]
    domain = _domain(f"grprole-{suffix}")
    member = User.objects.create(username=f"grprole-in-{suffix}")
    nonmember = User.objects.create(username=f"grprole-out-{suffix}")
    group = Group.objects.create(name=f"grprole-grp-{suffix}")
    group.user_set.add(member)
    su = User.objects.create(username=f"grprole-su-{suffix}", is_superuser=True)
    role = Role.objects.get(name="core.domain_owner")
    grouprole = GroupRole.objects.create(group=group, role=role, domain=domain)

    gr_admin = GroupRoleAdmin(GroupRole, admin_site)

    assert grouprole in gr_admin.get_queryset(_request(member)), (
        "a group member must see their group's role assignments"
    )
    assert grouprole not in gr_admin.get_queryset(_request(nonmember)), (
        "a non-member must not see another group's role assignments"
    )
    assert grouprole in gr_admin.get_queryset(_request(su)), "superuser must see all group role assignments"


def test_domain_admin_superuser_only():
    """Domains are superuser-only for now. A non-superuser gets no Domain
    visibility, view, or change permission even when they hold a role on a
    domain, so a read-only ``core.domain_viewer`` can never reach the editable
    storage fields. Superusers retain full access.
    """
    suffix = uuid4().hex[:10]
    held = _domain(f"domscope-held-{suffix}")
    user = User.objects.create(username=f"domscope-{suffix}")
    assign_role("core.domain_viewer", user, held)
    su = User.objects.create(username=f"domscope-su-{suffix}", is_superuser=True)

    domain_admin = DomainAdmin(Domain, admin_site)
    req = _request(user)

    assert not domain_admin.has_module_permission(req), "a non-superuser must not reach the Domain module"
    assert not domain_admin.has_view_permission(req, held), "a role on a domain must not grant view access"
    assert not domain_admin.has_change_permission(req, held), "a role on a domain must not grant change access"
    assert not domain_admin.has_add_permission(req), "only superusers may add domains"
    assert not domain_admin.has_delete_permission(req, held), "only superusers may delete domains"

    su_req = _request(su)
    assert domain_admin.has_module_permission(su_req), "superuser must reach the Domain module"
    assert held.name in set(domain_admin.get_queryset(su_req).values_list("name", flat=True)), (
        "superuser must see all domains"
    )
    assert domain_admin.has_change_permission(su_req, held), "superuser must be able to change domains"


def test_roles_via_groups_summarizes_and_links_to_filtered_changelist():
    """Inherited group roles render as a one-line summary plus a link to the
    GroupRole changelist filtered to the user's groups, rather than every
    assignment inline. This is what keeps an org-wide group spanning many domains
    from blowing up the User page: the count and a link, not N repeated rows."""
    suffix = uuid4().hex[:10]
    domain_a = _domain(f"viagrp-a-{suffix}")
    domain_b = _domain(f"viagrp-b-{suffix}")
    user = User.objects.create(username=f"viagrp-{suffix}")
    group = Group.objects.create(name=f"viagrp-grp-{suffix}")
    group.user_set.add(user)
    owner = Role.objects.get(name="core.domain_owner")
    viewer = Role.objects.get(name="core.domain_viewer")
    # Two roles on domain A, one on domain B: three assignments, all via one group.
    GroupRole.objects.create(group=group, role=owner, domain=domain_a)
    GroupRole.objects.create(group=group, role=viewer, domain=domain_a)
    GroupRole.objects.create(group=group, role=owner, domain=domain_b)

    html = str(PulpUserAdmin(User, admin_site).roles_via_groups(user))

    assert "3 role assignments via 1 group" in html, "summary states the assignment and group counts"
    # The link targets the GroupRole changelist, filtered to exactly this user's group.
    changelist = reverse("myadmin:core_grouprole_changelist")
    assert f'href="{changelist}?group__id__in={group.pk}"' in html, "link filters the changelist to the user's groups"
    assert html.isascii(), "summary uses only regular-keyboard characters"


def test_roles_via_groups_singular_grammar():
    """A single assignment via a single group reads in the singular (no stray 's')."""
    suffix = uuid4().hex[:10]
    domain = _domain(f"viagrp-one-{suffix}")
    user = User.objects.create(username=f"viagrp-one-{suffix}")
    group = Group.objects.create(name=f"viagrp-one-grp-{suffix}")
    group.user_set.add(user)
    GroupRole.objects.create(group=group, role=Role.objects.get(name="core.domain_owner"), domain=domain)

    html = str(PulpUserAdmin(User, admin_site).roles_via_groups(user))

    assert "1 role assignment via 1 group" in html, "singular grammar for a single assignment/group"
    assert "assignments" not in html and "groups" not in html, "no plural 's' in the singular case"


def test_roles_via_groups_empty_when_no_inherited_roles():
    """No groups, or groups with no roles, render '-' rather than an empty link."""
    suffix = uuid4().hex[:10]
    admin = PulpUserAdmin(User, admin_site)
    loner = User.objects.create(username=f"viagrp-none-{suffix}")
    assert admin.roles_via_groups(loner) == "-", "a user in no groups has nothing inherited"

    member = User.objects.create(username=f"viagrp-empty-{suffix}")
    empty_group = Group.objects.create(name=f"viagrp-empty-grp-{suffix}")
    empty_group.user_set.add(member)
    assert admin.roles_via_groups(member) == "-", "a group with no roles contributes nothing"

    assert admin.roles_via_groups(None) == "-", "no object (add page) renders '-'"


def test_direct_roles_summarizes_and_links_to_filtered_changelist():
    """Direct role assignments render as a one-line summary plus a link to the
    UserRole changelist filtered to the user, rather than every assignment inline.
    A user holding roles across many domains gets a count and a link, not N rows,
    which is what keeps the User page from timing out."""
    suffix = uuid4().hex[:10]
    domain_a = _domain(f"direct-a-{suffix}")
    domain_b = _domain(f"direct-b-{suffix}")
    user = User.objects.create(username=f"direct-{suffix}")
    # Drop the global role the user-creation signal auto-assigns, so the count
    # reflects only the roles this test sets up.
    UserRole.objects.filter(user=user).delete()
    owner = Role.objects.get(name="core.domain_owner")
    viewer = Role.objects.get(name="core.domain_viewer")
    UserRole.objects.create(user=user, role=owner, domain=domain_a)
    UserRole.objects.create(user=user, role=viewer, domain=domain_a)
    UserRole.objects.create(user=user, role=owner, domain=domain_b)

    html = str(PulpUserAdmin(User, admin_site).direct_roles(user))

    assert "3 direct role assignments" in html, "summary states the direct assignment count"
    changelist = reverse("myadmin:core_userrole_changelist")
    assert f'href="{changelist}?user__id__exact={user.pk}"' in html, "link filters the changelist to the user"
    assert html.isascii(), "summary uses only regular-keyboard characters"


def test_direct_roles_singular_grammar():
    """A single direct assignment reads in the singular (no stray 's')."""
    suffix = uuid4().hex[:10]
    domain = _domain(f"direct-one-{suffix}")
    user = User.objects.create(username=f"direct-one-{suffix}")
    UserRole.objects.filter(user=user).delete()  # drop the auto-assigned signal role
    UserRole.objects.create(user=user, role=Role.objects.get(name="core.domain_owner"), domain=domain)

    html = str(PulpUserAdmin(User, admin_site).direct_roles(user))

    assert "1 direct role assignment" in html, "singular grammar for a single assignment"
    assert "assignments" not in html, "no plural 's' in the singular case"


def test_direct_roles_empty_when_none():
    """A user with no direct roles (and the add page, obj=None) renders '-'."""
    admin = PulpUserAdmin(User, admin_site)
    loner = User.objects.create(username=f"direct-none-{uuid4().hex[:10]}")
    UserRole.objects.filter(user=loner).delete()  # drop the auto-assigned signal role
    assert admin.direct_roles(loner) == "-", "a user with no direct roles has nothing to summarize"
    assert admin.direct_roles(None) == "-", "no object (add page) renders '-'"


def test_direct_roles_link_opens_filtered_changelist():
    """The ?user__id__exact link must resolve (no DisallowedModelAdminLookup) and
    show only the target user's rows. A broken link would defeat the fix."""
    suffix = uuid4().hex[:10]
    domain = _domain(f"direct-link-{suffix}")
    user = User.objects.create(username=f"direct-link-{suffix}")
    other = User.objects.create(username=f"direct-link-other-{suffix}")
    UserRole.objects.create(user=user, role=Role.objects.get(name="core.domain_owner"), domain=domain)
    UserRole.objects.create(user=other, role=Role.objects.get(name="core.domain_viewer"), domain=domain)
    su = User.objects.create(username=f"direct-link-su-{suffix}", is_superuser=True)

    client = Client()
    client.force_login(su)
    page = client.get(reverse("myadmin:core_userrole_changelist"), {"user__id__exact": user.pk})
    content = page.content.decode()

    assert page.status_code == 200, "the filtered UserRole changelist link must resolve"
    assert user.username in content, "the filtered changelist shows the target user's rows"
    assert other.username not in content, "the filter excludes other users' rows"


def test_direct_roles_scoped_to_viewer():
    """direct_roles must not surface another user's role count to a non-superuser
    viewer. The linked changelist scopes a non-superuser to their own rows
    (UserRoleAdmin.get_queryset), so the count shown here must do the same; a
    superuser sees any user's count."""
    suffix = uuid4().hex[:10]
    domain = _domain(f"direct-scope-{suffix}")
    viewer = User.objects.create(username=f"direct-scope-{suffix}")
    other = User.objects.create(username=f"direct-scope-other-{suffix}")
    UserRole.objects.filter(user__in=[viewer, other]).delete()  # drop the auto-assigned signal roles
    UserRole.objects.create(user=other, role=Role.objects.get(name="core.domain_owner"), domain=domain)

    admin = PulpUserAdmin(User, admin_site)

    admin._request = _request(viewer)
    assert admin.direct_roles(other) == "-", "a non-superuser must not see another user's direct role count"

    admin._request = _request(other)
    assert "1 direct role assignment" in str(admin.direct_roles(other)), "a user sees their own direct role count"

    admin._request = _request(_su())
    assert "1 direct role assignment" in str(admin.direct_roles(other)), "a superuser sees any user's count"


def test_role_admin_form_rejects_nonexistent_object_id():
    """The role admin form resolves object_id against the selected content type: a
    nonexistent id (and a malformed one for a typed primary key) is rejected rather
    than saved as an orphaned assignment that would also break the changelist."""
    suffix = uuid4().hex[:10]
    user = User.objects.create(username=f"objid-{suffix}")
    role = Role.objects.get(name="core.domain_owner")
    domain_ct = ContentType.objects.get_for_model(Domain)
    base = {"user": user.pk, "role": role.pk, "content_type": domain_ct.pk}

    missing = UserRoleAdminForm(data={**base, "object_id": str(uuid4())})
    assert not missing.is_valid() and "object_id" in missing.errors, "nonexistent object id is rejected"
    malformed = UserRoleAdminForm(data={**base, "object_id": "not-a-uuid"})
    assert not malformed.is_valid() and "object_id" in malformed.errors, "malformed object id for a UUID pk is rejected"


def test_role_admin_list_filter_hidden_for_nonsuperuser():
    """A non-superuser's role changelist must expose no sidebar filters; those
    dropdowns would otherwise enumerate every role and domain name in the
    deployment. Superusers keep the full filter set.
    """
    suffix = uuid4().hex[:10]
    user = User.objects.create(username=f"listfilter-{suffix}")
    su = User.objects.create(username=f"listfilter-su-{suffix}", is_superuser=True)

    ur = UserRoleAdmin(UserRole, admin_site)
    gr = GroupRoleAdmin(GroupRole, admin_site)

    assert list(ur.get_list_filter(_request(user))) == [], "non-superuser must get no UserRole sidebar filters"
    assert list(gr.get_list_filter(_request(user))) == [], "non-superuser must get no GroupRole sidebar filters"
    assert len(list(ur.get_list_filter(_request(su)))) > 0, "superuser keeps the UserRole sidebar filters"
    assert len(list(gr.get_list_filter(_request(su)))) > 0, "superuser keeps the GroupRole sidebar filters"


def test_userrole_admin_scope_and_permission_matrix():
    """UserRoleAdmin scopes the changelist to the requesting user's own role
    entries (superusers see all), and any authenticated user may view while only
    superusers may add/change/delete.
    """
    suffix = uuid4().hex[:10]
    domain = _domain(f"urole-{suffix}")
    user = User.objects.create(username=f"urole-{suffix}")
    other = User.objects.create(username=f"urole-other-{suffix}")
    su = User.objects.create(username=f"urole-su-{suffix}", is_superuser=True)
    assign_role("core.domain_owner", user, domain)
    assign_role("core.domain_owner", other, domain)

    ur = UserRoleAdmin(UserRole, admin_site)
    req = _request(user)

    own = ur.get_queryset(req)
    assert own.exists() and all(r.user_id == user.id for r in own), "non-superuser sees only their own role entries"
    assert ur.get_queryset(_request(su)).count() >= own.count(), "superuser sees at least as many role entries"
    assert ur.has_view_permission(req), "an authenticated non-superuser may view role entries"
    assert not ur.has_add_permission(req), "non-superuser must not add role entries"
    assert not ur.has_change_permission(req), "non-superuser must not change role entries"
    assert not ur.has_delete_permission(req), "non-superuser must not delete role entries"
    assert ur.has_add_permission(_request(su)) and ur.has_change_permission(_request(su)), "superuser may manage"


def test_role_change_page_renders_for_view_only_user():
    """A view-only (non-superuser) user may open a role's change page. Django strips
    every field from the form when the user lacks change permission, so the form must
    not assume the scope fields are present. Regression test for a
    ``KeyError('content_type')`` 500 on the GroupRole/UserRole change page.
    """
    suffix = uuid4().hex[:10]
    domain = _domain(f"viewonly-{suffix}")
    member = User.objects.create(username=f"viewonly-{suffix}")
    group = Group.objects.create(name=f"viewonly-grp-{suffix}")
    group.user_set.add(member)
    role = Role.objects.get(name="core.domain_owner")
    grouprole = GroupRole.objects.create(group=group, role=role, domain=domain)
    userrole = UserRole.objects.create(user=member, role=role, domain=domain)

    client = Client()
    client.force_login(member)

    gr_page = client.get(reverse("myadmin:core_grouprole_change", args=[grouprole.pk]))
    ur_page = client.get(reverse("myadmin:core_userrole_change", args=[userrole.pk]))

    assert gr_page.status_code == 200, "view-only user must be able to open a GroupRole change page"
    assert ur_page.status_code == 200, "view-only user must be able to open a UserRole change page"


def test_group_member_sees_role_assignments_summary():
    """A non-superuser group member sees their group's role assignment count and a
    link to the GroupRole changelist filtered to the group on the Group Change page."""
    suffix = uuid4().hex[:10]
    domain = _domain(f"memberinline-{suffix}")
    member = User.objects.create(username=f"memberinline-{suffix}")
    group = Group.objects.create(name=f"memberinline-grp-{suffix}")
    group.user_set.add(member)
    role = Role.objects.get(name="core.domain_owner")
    GroupRole.objects.create(group=group, role=role, domain=domain)

    client = Client()
    client.force_login(member)
    group_page = client.get(reverse("myadmin:core_group_change", args=[group.pk]))

    assert group_page.status_code == 200, "a member must be able to open their group's change page"
    html = group_page.content.decode()
    changelist = reverse("myadmin:core_grouprole_changelist")
    assert "1 role assignment - " in html, "a member must see their group's role assignment count"
    assert f"{changelist}?group__id__exact={group.pk}" in html, "the link targets this group's GroupRole changelist"


def test_nonmember_cannot_open_other_groups_change_page():
    """A non-superuser must not reach the Change page of a group they do not belong
    to; PulpGroupAdmin scopes page access to membership. Guards the security side of
    the obj=None inline fix, which is not itself an access boundary."""
    suffix = uuid4().hex[:10]
    member = User.objects.create(username=f"nonmember-{suffix}")
    other_group = Group.objects.create(name=f"nonmember-other-{suffix}")

    client = Client()
    client.force_login(member)
    page = client.get(reverse("myadmin:core_group_change", args=[other_group.pk]))

    assert page.status_code != 200, "a non-member must not open another group's change page"


def test_group_member_empty_role_assignments_renders():
    """A member's group with no role assignments renders the Change page and the
    role assignments section without error, not a 500."""
    suffix = uuid4().hex[:10]
    member = User.objects.create(username=f"emptyinline-{suffix}")
    group = Group.objects.create(name=f"emptyinline-grp-{suffix}")
    group.user_set.add(member)

    client = Client()
    client.force_login(member)
    page = client.get(reverse("myadmin:core_group_change", args=[group.pk]))

    assert page.status_code == 200, "a member must open their group's page even with no roles"
    assert "Role assignments" in page.content.decode(), "the empty role assignments section still renders"


def test_userrole_admin_form_scope_validation():
    """The UserRole admin form treats the scope fields as optional (a domain-scoped
    role is valid), requires content_type/object_id as a pair, and rejects setting
    both a domain and an object-level scope.
    """
    suffix = uuid4().hex[:10]
    domain = _domain(f"uform-{suffix}")
    user = User.objects.create(username=f"uform-{suffix}")
    role = Role.objects.get(name="core.domain_owner")
    domain_ct = ContentType.objects.get_for_model(Domain)
    base = {"user": user.pk, "role": role.pk}

    assert UserRoleAdminForm(data={**base, "domain": domain.pk}).is_valid(), "role+domain is valid (domain-scoped)"
    object_level = UserRoleAdminForm(data={**base, "content_type": domain_ct.pk, "object_id": str(domain.pk)})
    assert object_level.is_valid(), "role+content_type+object_id is valid (object-level)"
    ct_only = UserRoleAdminForm(data={**base, "content_type": domain_ct.pk})
    assert not ct_only.is_valid() and "object_id" in ct_only.errors, "content_type without object_id is rejected"
    id_only = UserRoleAdminForm(data={**base, "object_id": str(domain.pk)})
    assert not id_only.is_valid() and "content_type" in id_only.errors, "object_id without content_type is rejected"
    both = UserRoleAdminForm(
        data={**base, "domain": domain.pk, "content_type": domain_ct.pk, "object_id": str(domain.pk)}
    )
    assert not both.is_valid(), "domain and object-level scope are mutually exclusive"


def test_group_save_with_many_role_assignments():
    """Saving the Group page must not fail with "Please submit at most 0 forms" when
    the group holds more than 1000 role assignments. Django caps a read-only
    inline's formset at max_num (0, no add permission) + 1000 rows, so rendering
    every GroupRole as an inline row broke the save for large groups."""
    suffix = uuid4().hex[:10]
    group = Group.objects.create(name=f"bigroles-grp-{suffix}")
    newcomer = User.objects.create(username=f"bigroles-new-{suffix}")
    su = User.objects.create(username=f"bigroles-su-{suffix}", is_superuser=True, is_staff=True)
    role = Role.objects.get(name="core.domain_owner")
    domains = Domain.objects.bulk_create(
        Domain(
            name=f"bigroles-{suffix}-{i}",
            storage_class="pulpcore.app.models.storage.FileSystem",
            storage_settings={"MEDIA_ROOT": "/var/lib/pulp/media/", "location": "/var/lib/pulp/media/"},
        )
        for i in range(1001)
    )
    GroupRole.objects.bulk_create(GroupRole(group=group, role=role, domain=d) for d in domains)

    client = Client()
    client.force_login(su)
    url = reverse("myadmin:core_group_change", args=[group.pk])
    data = {"name": group.name, "users": [newcomer.pk]}
    # Submit whatever management forms the page renders, as the browser would.
    for inline in client.get(url).context["inline_admin_formsets"]:
        mgmt = inline.formset.management_form
        data.update({mgmt.add_prefix(k): v for k, v in mgmt.initial.items()})
    response = client.post(url, data)

    assert response.status_code == 302, "group save must succeed, not fail with 'Please submit at most 0 forms'"
    assert group.user_set.filter(pk=newcomer.pk).exists(), "the added user must be saved to the group"


def test_user_group_domain_pages_render_role_sections():
    """The User change page shows a direct-roles summary link plus the 'Roles via
    groups' section; the Group page shows a role summary link; the Domain page lists the
    UserRole/GroupRole assignments targeting it. Rendered via the admin Client.
    """
    suffix = uuid4().hex[:10]
    domain = _domain(f"uxpage-{suffix}")
    user = User.objects.create(username=f"uxpage-{suffix}")
    group = Group.objects.create(name=f"uxpage-grp-{suffix}")
    group.user_set.add(user)
    su = User.objects.create(username=f"uxpage-su-{suffix}", is_superuser=True)
    role = Role.objects.get(name="core.domain_owner")
    assign_role("core.domain_owner", user, domain)
    GroupRole.objects.create(group=group, role=role, domain=domain)

    client = Client()
    client.force_login(su)
    user_page = client.get(reverse("myadmin:auth_user_change", args=[user.pk])).content.decode()
    group_resp = client.get(reverse("myadmin:core_group_change", args=[group.pk]))
    group_page = group_resp.content.decode()
    domain_page = client.get(reverse("myadmin:core_domain_change", args=[domain.pk])).content.decode()

    assert "view in UserRole admin" in user_page, "User page must link to the user's direct roles"
    assert "core.domain_owner" not in user_page, (
        "the User page must summarize direct roles, not render each assignment as an inline "
        "row (a re-added UserRoleInline would list role names and reintroduce the timeout)"
    )
    assert "Roles via groups" in user_page and "view in GroupRole admin" in user_page, (
        "User page must show the inherited-roles section and link to it"
    )
    assert "view in GroupRole admin" in group_page, "Group page must link to the group's role assignments"
    assert not any(f.formset.model is GroupRole for f in group_resp.context["inline_admin_formsets"]), (
        "the Group page must summarize role assignments, not render each as an inline row "
        "(a re-added GroupRoleInline caps the save at 1000 rows: 'Please submit at most 0 forms')"
    )
    assert "core.domain_owner" in domain_page and user.username in domain_page and group.name in domain_page, (
        "Domain page must list the user and group role assignments targeting it"
    )


def _su():
    """Unsaved superuser. These admin methods only read ``request.user.is_superuser``,
    so no DB row is needed; unsaved avoids the user-creation signal that assigns a role
    (keeping these tests free of UserRole side effects)."""
    return User(username="su", is_superuser=True, is_staff=True)


# --- PULP-2583: searchable (autocomplete) dropdowns + alphabetical domains ---


def test_admin_autocomplete_wiring_passes_system_checks():
    """autocomplete_fields require every target model registered on the admin site
    with search_fields; a missing registration raises admin.E039 and a missing
    search_fields raises admin.E040. This catches both for the whole site."""
    serious = [e for e in admin_site.check(None) if e.is_serious()]
    assert serious == [], serious


def test_userrole_and_grouprole_autocomplete_fields():
    assert UserRoleAdmin.autocomplete_fields == ["user", "role", "domain", "content_type"]
    assert GroupRoleAdmin.autocomplete_fields == ["group", "role", "domain", "content_type"]


def test_role_admins_render_autocomplete_widgets():
    """Each scoped FK on the UserRole/GroupRole add form uses the type-to-filter
    AutocompleteSelect widget rather than a plain <select>."""
    su = _su()
    for admin_cls, model, user_field in ((UserRoleAdmin, UserRole, "user"), (GroupRoleAdmin, GroupRole, "group")):
        form = admin_cls(model, admin_site).get_form(_request(su))()
        for name in (user_field, "role", "domain", "content_type"):
            # The admin wraps FK widgets in RelatedFieldWidgetWrapper (the +/edit icons);
            # the autocomplete widget is the wrapped inner widget.
            widget = form.fields[name].widget
            inner = getattr(widget, "widget", widget)
            assert isinstance(inner, AutocompleteSelect), f"{model.__name__}.{name}"


def test_content_type_admin_narrowed_to_role_target_types():
    """The content_type autocomplete search reads ContentTypeAdmin.get_queryset, so
    it must stay narrowed to content types some role grants permissions on."""
    expected = set(ContentType.objects.filter(permission__role__isnull=False).distinct())
    assert expected, "seeded service roles must grant permissions on at least one content type"
    qs = ContentTypeAdmin(ContentType, admin_site).get_queryset(_request(_su()))
    assert set(qs) == expected
    # Row count, not just membership: a ContentType can join to several role-granted
    # permissions, so without distinct() the queryset would repeat it and set() would
    # still match. The count catches a dropped distinct() that shows duplicate options.
    assert qs.count() == len(expected), "queryset must be de-duplicated (distinct), no repeated content types"


def test_domain_admin_ordered_by_name():
    """Domains sort alphabetically (Domain has no alphabetical default ordering), so
    both the changelist and the domain autocomplete dropdown are name-ordered."""
    assert DomainAdmin.ordering == ["name"]


def test_role_admin_ordered_by_name():
    """Role has no default ordering, so the role autocomplete dropdown would come back
    in arbitrary DB order without this (label_from_instance does not reach the ajax list)."""
    assert RoleAdmin.ordering == ["name"]


def test_role_autocomplete_shows_plain_name():
    """The autocomplete dropdown builds its text from str(obj); Role inherits
    BaseModel.__str__ ('<Role: name>'), so the view must substitute the plain name."""
    view = PulpAutocompleteJsonView()
    role = Role(name="rbac-plain-name")
    assert view.serialize_result(role, "pk")["text"] == "rbac-plain-name"
