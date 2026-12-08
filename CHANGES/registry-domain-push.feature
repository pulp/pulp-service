Container registry pushes (``podman push`` / ``oras push`` to ``/v2/``) now work for domain members: the
registry authenticates with the same X-RH-IDENTITY classes as the REST API and allows a push when the
user's domain, namespace or distribution roles grant it, instead of allowing pushes for superusers only.
Registry requests now require an authenticated identity, and reads and ``/v2/_catalog`` are limited to
repositories the user can read: their own domains, ``public-*`` domains, DOMAIN_ACCESS_POLICIES readonly
groups and the admin-readonly group. Previously any client could pull any repository and the catalog
listed every domain.
