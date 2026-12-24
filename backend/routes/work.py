"""The board: cards, projects, milestones and workflow requests."""

from fastapi import APIRouter, HTTPException, Request
from pydantic import AliasChoices, BaseModel, Field
from .. import auth, board, members, mesh, projects, store, workflow
from ..clearances import clearance_for
from .support import (_app_unverified, _board_author, _member, _workflow_actor, _workflow_human)

router = APIRouter()


class CardCreate(BaseModel):
    title: str
    body: str = ""
    project: str | None = None
    assignee: str | None = None
    next_action: str | None = None
    done_when: str | None = None
    links: list[dict] | None = None  # [{url, label}]; board._links checks each
    milestone: int | None = None


class CardUpdate(BaseModel):
    state: str | None = None
    assignee: str | None = None
    title: str | None = None
    body: str | None = None
    project: str | None = None
    next_action: str | None = None
    done_when: str | None = None
    links: list[dict] | None = None  # replaces the card's list
    note: str | None = None
    context_id: str | None = None
    blocked_reason: str | None = None  # unclear | waiting | cannot: required when the card moves to blocked
    waiting_on: str | None = None  # what a waiting card waits on, or what a cannot card lacks
    milestone: int | None = None  # a milestone of the card's project; 0 clears it
    help_wanted: bool | None = None  # ask the agents you may assign to; the first to claim takes it
    help_roles: list[str] | None = None  # with help_wanted: only agents of these classes (policy `roles`)


class CardComment(BaseModel):
    text: str
    context_id: str | None = None


class ParentSet(BaseModel):
    parent_id: int | None = None  # null frees the card
    context_id: str | None = None


class DependencyAdd(BaseModel):
    depends_on: int
    context_id: str | None = None


class ReferenceCreate(BaseModel):
    provider: str
    kind: str
    external_id: str
    url: str
    label: str
    workflow_id: int | None = None  # a workflow on this same card
    last_seen_state: str | None = None  # typed by hand: a hint, never checked by Beacon
    last_seen_at: float | None = None
    context_id: str | None = None


class ReferenceUpdate(BaseModel):
    """Only the fields sent change; an explicit null clears workflow_id and the last_seen_* hint."""
    provider: str | None = None
    kind: str | None = None
    external_id: str | None = None
    url: str | None = None
    label: str | None = None
    workflow_id: int | None = None
    last_seen_state: str | None = None
    last_seen_at: float | None = None
    context_id: str | None = None


class WorkflowCreateRequest(BaseModel):
    kind: str
    eligible_responder: str
    capability: str
    clearance: int = Field(validation_alias=AliasChoices("clearance", "tier"))  # `tier`: the name before the rename
    title: str
    summary: str
    options: list[str] = []
    target: dict = {}
    plan_revision: str
    plan_hash: str
    expires_at: float | None = None
    context_id: str | None = None  # the A2A thread the request was made under, kept in the card's history
    consulted: list[dict] = []  # peers asked first: [{agent, said, context_id?}]
    consult_skipped: str | None = None  # why none was, when asking a person
    urgent_reason: str | None = None  # why it cannot wait for working hours
    replaces: int | None = None  # an earlier request of yours on this card, which this one takes the place of


class WorkflowResponseRequest(BaseModel):
    action: str
    response: object = None
    plan_revision: str
    plan_hash: str
    context_id: str | None = None


class WorkflowEscalateRequest(BaseModel):
    reason: str
    context_id: str | None = None


class WorkflowWithdrawRequest(BaseModel):
    reason: str
    context_id: str | None = None


class WorkflowReportRequest(BaseModel):
    outcome: str  # executed | failed
    note: str
    links: list[dict] = []  # evidence: [{url, label}]
    context_id: str | None = None


class WorkflowReviseRequest(BaseModel):
    plan_revision: str
    plan_hash: str
    title: str | None = None
    summary: str | None = None
    options: list[str] | None = None
    target: dict | None = None
    expires_at: float | None = None
    context_id: str | None = None


def _workflow_view_actor(request: Request) -> str:
    if getattr(request.state, "workflow_agent", None):
        return request.state.workflow_agent
    if getattr(request.state, "auth_via_mcp", False):
        return mesh.BEACON_PEER
    user = auth.current_user(request)
    return (user or {}).get("email") or mesh.BEACON_PEER


def _workflow_response_actor(request: Request) -> str:
    if getattr(request.state, "workflow_agent", None):
        return request.state.workflow_agent
    user = auth.current_user(request)
    return (user or {}).get("email") or mesh.BEACON_PEER


def _validate_workflow_kind(kind: str, clearance: int) -> None:
    workflow.validate_kind_for_clearance(kind, clearance)


def _create_workflow(card_id: int, body: WorkflowCreateRequest, request: Request) -> dict:
    _validate_workflow_kind(body.kind, body.clearance)
    try:
        expected_clearance, _ = clearance_for(body.capability)
    except KeyError:
        expected_clearance = None
    if expected_clearance is not None and int(expected_clearance) != body.clearance:
        raise workflow.WorkflowError(f"capability {body.capability!r} is clearance {expected_clearance.name}, not CL{body.clearance}")
    actor = _workflow_actor(request)
    return workflow.create(
        card_id=card_id, kind=body.kind, requester=actor,
        eligible_responder=body.eligible_responder, capability=body.capability,
        clearance=body.clearance, title=body.title, summary=body.summary, options=body.options,
        target=body.target, plan_revision=body.plan_revision, plan_hash=body.plan_hash,
        expires_at=body.expires_at, context_id=body.context_id,
        consulted=body.consulted, consult_skipped=body.consult_skipped, urgent_reason=body.urgent_reason, replaces=body.replaces,
    )


def _respond_workflow(request_id: int, body: WorkflowResponseRequest, request: Request) -> dict:
    if _app_unverified(request) and workflow.get(request_id, actor=_workflow_view_actor(request), human=True)["clearance"] >= 4:
        raise HTTPException(403, f"workflow request {request_id} is CL4 or CL5: confirm the answer with Face ID or Touch ID in the app")
    return workflow.respond(
        request_id, actor=_workflow_response_actor(request), human=_workflow_human(request),
        action=body.action, response=body.response,
        plan_revision=body.plan_revision, plan_hash=body.plan_hash, context_id=body.context_id,
    )


def _member_may_assign(request: Request, assignee: str | None, current: str | None = None) -> None:
    """A member hands work only to their own agents and to the ones the policy
    opens to every member, so a card never reaches an agent that is someone
    else's. Unassigning is theirs to do, and so is keeping the assignee a card
    already has (an operator may have given it to someone else's agent)."""
    if (member := _member(request)) and assignee and assignee != current \
            and assignee not in members.assignable_ids(member):
        raise HTTPException(403, "a member can assign cards only to their own agents "
                                 "and to the agents the policy opens to members")


class ProjectCreate(BaseModel):
    name: str
    goal: str  # an activity's purpose
    done_when: str | None = None  # a project's; an activity has none
    kind: str = "project"  # project | activity
    owner: str | None = None  # left out: the caller
    links: list[dict] | None = None
    confirm_new: bool = False  # create it although a similar one is open


class ProjectMerge(BaseModel):
    into: int  # the project that stays


class ProjectUpdate(BaseModel):
    name: str | None = None
    goal: str | None = None
    done_when: str | None = None
    owner: str | None = None  # "" hands it to the operators
    state: str | None = None  # active | paused | done | abandoned
    status: str | None = None
    links: list[dict] | None = None
    note: str | None = None
    evidence_links: list[dict] | None = None  # needed for state "done", or no_evidence_because
    no_evidence_because: str | None = None
    kind: str | None = None  # project | activity; to a project it needs done_when


class MilestoneCreate(BaseModel):
    title: str
    done_when: str
    due: str | None = None


class MilestoneUpdate(BaseModel):
    title: str | None = None
    done_when: str | None = None
    due: str | None = None  # "" clears it
    state: str | None = None  # open | done
    remove: bool = False
    evidence_links: list[dict] | None = None
    no_evidence_because: str | None = None


@router.post("/api/projects/{project_id}/milestones")
def milestone_add(project_id: int, body: MilestoneCreate, request: Request) -> dict:
    return _project_for_viewer(request, projects.add_milestone(_board_author(request), project_id, **body.model_dump()))


@router.patch("/api/projects/{project_id}/milestones/{milestone_id}")
def milestone_change(project_id: int, milestone_id: int, body: MilestoneUpdate, request: Request) -> dict:
    return _project_for_viewer(request, projects.change_milestone(
        _board_author(request), project_id, milestone_id, **body.model_dump()))


@router.get("/api/roles")
def role_list(request: Request) -> list[dict]:
    """The agent classes the policy declares, and whom of each the viewer may ask."""
    return board.role_directory(_board_author(request))


@router.get("/api/projects")
def project_list(request: Request, include_closed: bool = False) -> list[dict]:
    return projects.list_projects(_board_author(request), include_closed)


@router.post("/api/projects")
def project_create(body: ProjectCreate, request: Request) -> dict:
    given = body.model_dump()
    if "owner" not in body.model_fields_set:
        given["owner"] = projects.DEFAULT
    return _project_for_viewer(request, projects.create(_board_author(request), **given))


@router.get("/api/projects/{project_id}")
def project_get(project_id: int, request: Request) -> dict:
    return _project_for_viewer(request, projects.get(_board_author(request), project_id))


@router.patch("/api/projects/{project_id}")
def project_update(project_id: int, body: ProjectUpdate, request: Request) -> dict:
    given = body.model_dump()
    if "owner" not in body.model_fields_set:
        given["owner"] = projects.DEFAULT
    return _project_for_viewer(request, projects.update(_board_author(request), project_id, **given))


@router.post("/api/projects/{project_id}/merge")
def project_merge(project_id: int, body: ProjectMerge, request: Request) -> dict:
    return _project_for_viewer(request, projects.merge(_board_author(request), project_id, body.into))


@router.post("/api/projects/{project_id}/comments")
def project_comment(project_id: int, body: CardComment, request: Request) -> dict:
    return _project_for_viewer(request, projects.comment(_board_author(request), project_id, body.text))


def _project_for_viewer(request: Request, project: dict) -> dict:
    """A member sees every card of a project they take part in, except intake cards the
    operators keep from members."""
    if member := _member(request):
        return {**project, "card_list": list(filter(members.card_filter(member), project["card_list"]))}
    return project


@router.get("/api/board/assignees")
def board_assignees(request: Request) -> list[str]:
    """The agents the viewer may give a card to: for the assignee dropdowns."""
    allowed = members.assignable_ids(member) if (member := _member(request)) else None
    return sorted(a.id for a in store.list_agents() if a.reach and (allowed is None or a.id in allowed))


@router.get("/api/board")
def board_list(request: Request, project: str | None = None, assignee: str | None = None, state: str | None = None,
               include_done: bool = False) -> list[dict]:
    cards = board.list_cards(project, assignee, state, include_done)
    if member := _member(request):
        return list(filter(members.card_filter(member), cards))
    return cards


def _for_viewer(request: Request, card: dict) -> dict:
    """A member sees the cards a card is related to only if they may see those cards too. Their
    answer also says whether they may change this one or only comment on it (a card of someone else's
    in a project they take part in), so that a client offers only what members.check will allow."""
    if member := _member(request):
        return board.restrict(card, lambda c: members.card_visible(member, c)) | {
            "can": {"change": members.card_manageable(member, card)}}
    return card


def _member_may_see(request: Request, card_id: int | None) -> None:
    """A member cannot relate a card to one they may not see: the answer would say it exists."""
    member = _member(request)
    if member and card_id is not None and not members.card_visible(member, board.get_card(card_id)):
        raise store.NotFound(f"card {card_id} not found")


@router.get("/api/board/cards/{card_id}")
def board_card(card_id: int, request: Request) -> dict:
    return _for_viewer(request, board.get_card(card_id))


@router.post("/api/board/cards")
def board_create(body: CardCreate, request: Request) -> dict:
    _member_may_assign(request, body.assignee)
    return board.create_card(_board_author(request), body.title, body.body, body.project, body.assignee,
                             next_action=body.next_action, done_when=body.done_when, links=body.links,
                             milestone=body.milestone)


@router.patch("/api/board/cards/{card_id}")
def board_update(card_id: int, body: CardUpdate, request: Request) -> dict:
    _member_may_assign(request, body.assignee, board.get_card(card_id)["assignee"])
    return _for_viewer(request, board.update_card(_board_author(request), card_id, **body.model_dump()))


@router.post("/api/board/cards/{card_id}/comments")
def board_comment(card_id: int, body: CardComment, request: Request) -> dict:
    return _for_viewer(request, board.comment(_board_author(request), card_id, body.text, body.context_id))


@router.put("/api/board/cards/{card_id}/parent")
def card_parent(card_id: int, body: ParentSet, request: Request) -> dict:
    """Make the card part of another, or free it with a null parent_id."""
    _member_may_see(request, body.parent_id)
    return _for_viewer(request, board.set_parent(_board_author(request), card_id, body.parent_id, body.context_id))


@router.post("/api/board/cards/{card_id}/dependencies")
def card_dependency_add(card_id: int, body: DependencyAdd, request: Request) -> dict:
    _member_may_see(request, body.depends_on)
    return _for_viewer(request, board.add_dependency(_board_author(request), card_id, body.depends_on, body.context_id))


@router.delete("/api/board/cards/{card_id}/dependencies/{depends_on}")
def card_dependency_remove(card_id: int, depends_on: int, request: Request, context_id: str | None = None) -> dict:
    return _for_viewer(request, board.remove_dependency(_board_author(request), card_id, depends_on, context_id))


@router.get("/api/board/cards/{card_id}/references")
def card_references(card_id: int) -> list[dict]:
    return board.get_card(card_id)["references"]


@router.post("/api/board/cards/{card_id}/references")
def card_reference_add(card_id: int, body: ReferenceCreate, request: Request) -> dict:
    return board.add_reference(_board_author(request), card_id, **body.model_dump())


@router.patch("/api/board/cards/{card_id}/references/{ref_id}")
def card_reference_update(card_id: int, ref_id: int, body: ReferenceUpdate, request: Request) -> dict:
    return board.update_reference(_board_author(request), card_id, ref_id, **body.model_dump(exclude_unset=True))


@router.delete("/api/board/cards/{card_id}/references/{ref_id}")
def card_reference_remove(card_id: int, ref_id: int, request: Request, context_id: str | None = None) -> dict:
    return board.remove_reference(_board_author(request), card_id, ref_id, context_id)


@router.get("/api/board/cards/{card_id}/workflows")
def card_workflows(card_id: int, request: Request, state: str | None = None) -> list[dict]:
    board.get_card(card_id)
    return workflow.list_requests(card_id=card_id, state=state, actor=_workflow_view_actor(request), human=_workflow_human(request))


@router.post("/api/board/cards/{card_id}/workflows")
def create_card_workflow(card_id: int, body: WorkflowCreateRequest, request: Request) -> dict:
    return _create_workflow(card_id, body, request)


@router.get("/api/workflows")
def workflows_list(request: Request, card_id: int | None = None, state: str | None = None,
                   include_done: bool = True) -> list[dict]:
    found = workflow.list_requests(card_id=card_id, state=state, include_done=include_done,
                                   actor=_workflow_view_actor(request), human=_workflow_human(request))
    if member := _member(request):
        return [members.workflow_view(r) for r in found if members.workflow_visible(member, r)]
    return found


@router.get("/api/workflows/{request_id}")
def workflow_get(request_id: int, request: Request) -> dict:
    found = workflow.get(request_id, actor=_workflow_view_actor(request), human=_workflow_human(request))
    return members.workflow_view(found) if _member(request) else found


@router.post("/api/workflows/{request_id}/respond")
def workflow_respond(request_id: int, body: WorkflowResponseRequest, request: Request) -> dict:
    return _respond_workflow(request_id, body, request)


@router.post("/api/workflows/{request_id}/require-human")
def workflow_require_human(request_id: int, body: WorkflowEscalateRequest, request: Request) -> dict:
    """"I am not sure": send a pending request to a person. From then on only a person in the web
    page may answer it. One-way; see workflow.escalate."""
    return workflow.escalate(request_id, actor=_workflow_response_actor(request), human=_workflow_human(request),
                             reason=body.reason, context_id=body.context_id)


@router.post("/api/workflows/{request_id}/revise")
def workflow_revise(request_id: int, body: WorkflowReviseRequest, request: Request) -> dict:
    """The requester's changed plan, while the request waits or after "changes requested"."""
    return workflow.revise(request_id, actor=_workflow_actor(request), **body.model_dump())


@router.post("/api/workflows/{request_id}/withdraw")
def workflow_withdraw(request_id: int, body: WorkflowWithdrawRequest, request: Request) -> dict:
    return workflow.withdraw(request_id, actor=_workflow_actor(request), **body.model_dump())


@router.post("/api/workflows/{request_id}/report")
def workflow_report(request_id: int, body: WorkflowReportRequest, request: Request) -> dict:
    return workflow.report(request_id, actor=_workflow_actor(request), **body.model_dump())
