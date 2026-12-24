import uuid
from types import SimpleNamespace

from app.permissions import can

OPS_ACTIONS = (
    "templates.manage",
    "points.manage",
    "inspections.manage",
    "tasks.view_all",
    "tasks.work_any",
    "tasks.reopen",
    "reports.view",
    "analytics.view",
)


def _user(role: str, *, active: bool = True) -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid.uuid4(),
        role=role,
        is_active=active,
        workspace_id=uuid.uuid4(),
    )


def test_owner_can_everything_in_own_workspace():
    user = _user("owner")
    assert can(user, "team.manage", workspace_id=user.workspace_id)
    for action in OPS_ACTIONS:
        assert can(user, action, workspace_id=user.workspace_id)
    assert can(user, "tasks.view", workspace_id=user.workspace_id, assignee_id=uuid.uuid4())
    assert can(user, "tasks.work", workspace_id=user.workspace_id, assignee_id=uuid.uuid4())


def test_only_owner_has_operation_rights():
    user = _user("inspector")
    assert not can(user, "team.manage", workspace_id=user.workspace_id)
    for action in OPS_ACTIONS:
        assert not can(user, action, workspace_id=user.workspace_id)
    assert not can(user, "tasks.view", workspace_id=user.workspace_id, assignee_id=user.id)


def test_worker_only_own_tasks():
    user = _user("worker")
    assert can(user, "tasks.view", workspace_id=user.workspace_id, assignee_id=user.id)
    assert can(user, "tasks.work", workspace_id=user.workspace_id, assignee_id=user.id)

    assert not can(user, "tasks.view", workspace_id=user.workspace_id, assignee_id=uuid.uuid4())
    assert not can(user, "tasks.work", workspace_id=user.workspace_id, assignee_id=uuid.uuid4())
    assert not can(user, "tasks.view", workspace_id=user.workspace_id)
    assert not can(user, "tasks.reopen", workspace_id=user.workspace_id, assignee_id=user.id)
    assert not can(user, "team.manage", workspace_id=user.workspace_id)
    for action in (
        "templates.manage",
        "points.manage",
        "inspections.manage",
        "reports.view",
        "analytics.view",
    ):
        assert not can(user, action, workspace_id=user.workspace_id)


def test_foreign_workspace_inactive_and_anonymous_denied():
    user = _user("owner")
    foreign = uuid.uuid4()
    assert not can(user, "templates.manage", workspace_id=foreign)
    assert not can(user, "tasks.view", workspace_id=foreign, assignee_id=user.id)
    assert not can(_user("owner", active=False), "templates.manage")
    assert not can(None, "templates.manage")
