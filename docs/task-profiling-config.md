# Task Profiling Configuration

A task profiling configuration records how a particular Pulp task should be profiled:
which task, against which repository, with what sampling probability, and which
profilers to enable. Configurations are managed through a REST API with full CRUD
support.

> **Scope**: This API is the configuration surface and persistence only. Creating a
> configuration stores it and makes it manageable, but no task dispatch or execution
> path reads or acts on it yet — enabling profilers at runtime based on these
> configurations is tracked separately. Creating a configuration today has no effect on
> how tasks run.

## Access control

The task profiling configuration endpoints are **administrator-only**: every action
(create, retrieve, list, update, partial update, delete) is restricted to superusers.
Non-administrator principals receive a permission error.

## Fields

| Field         | Description |
|---------------|-------------|
| `name`        | A unique, non-empty name for the configuration. |
| `repository`  | The `pulp_href` of an existing repository to profile the task against. |
| `task_name`   | The dotted import path of a registered, dispatchable task (for example `pulp_service.app.tasks.util.no_op_task`). |
| `probability` | A number in the inclusive range `0.0`–`1.0`. |
| `profilers`   | A non-empty list of profiler names, each one of `memory`, `pyinstrument`, or `memray`. Duplicates are rejected. |

Every field is validated on create and update. An invalid request is rejected with a
`400` response that names the offending field:

- `name` — required and must be non-empty and unique across configurations.
- `repository` — must be a `pulp_href` that resolves to an existing repository.
- `task_name` — must import to a callable (an unknown or non-dispatchable task is rejected).
- `probability` — must be within `0.0`–`1.0`.
- `profilers` — must be a non-empty list with no duplicates and only supported profiler names.

## Getting started

Set the following variables to simplify the commands in this guide:

```bash
BASE_URL=https://packages.redhat.com
DOMAIN=default
API_BASE=${BASE_URL}/api/pulp/${DOMAIN}/api/v3
AUTH="-u 'admin:password'"
```

Replace the credentials with your administrator credentials.

## Creating a configuration

```bash
curl ${AUTH} -X POST ${API_BASE}/task_profiling_config/ \
  -H 'Content-Type: application/json' \
  -d '{
    "name": "profile-sync-my-repo",
    "repository": "/api/pulp/default/api/v3/repositories/rpm/rpm/01234567-89ab-cdef-0123-456789abcdef/",
    "task_name": "pulp_service.app.tasks.util.no_op_task",
    "probability": 0.1,
    "profilers": ["memory", "pyinstrument"]
  }'
```

The response includes the configuration's `pulp_href`. Use it for subsequent operations.

## Retrieving and listing

```bash
# List all configurations
curl ${AUTH} ${API_BASE}/task_profiling_config/

# Retrieve one
curl ${AUTH} ${API_BASE}/task_profiling_config/<uuid>/
```

## Updating

Replace all fields with `PUT`, or change individual fields with `PATCH`:

```bash
curl ${AUTH} -X PATCH ${API_BASE}/task_profiling_config/<uuid>/ \
  -H 'Content-Type: application/json' \
  -d '{"probability": 0.5}'
```

## Deleting

```bash
curl ${AUTH} -X DELETE ${API_BASE}/task_profiling_config/<uuid>/
```
