Container registry pushes (``podman push`` / ``oras push`` to ``/v2/``) now work for domain members: the
registry authenticates with the same X-RH-IDENTITY classes as the REST API and allows a push when the
user's domain, namespace or distribution roles grant it, instead of allowing pushes for superusers only.
Registry requests, including reads, now require an authenticated identity; empty Basic credentials are no
longer accepted as anonymous.
