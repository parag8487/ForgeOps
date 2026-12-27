# SPDX-License-Identifier: Apache-2.0
"""An engineer's answer is accepted only when it fits this project and can be acted on."""

from __future__ import annotations

from typing import Any

import pytest
from src.core.plan_contract import TOPICS, Answer, Consultation, FileProposal, Service
from src.core.project_dossier import ProjectDossier, ProjectFile, build_dossier
from src.engineer.checks import (
    STILL_OPEN,
    Decision,
    answer_problems,
    applicable_questions,
    chosen_places,
    consultation_problems,
    decided_anew,
    fill_recommended,
    ground_consultation,
    is_at_home,
    normalise_proposal,
    proposal_problems,
    to_carry_out,
)
from src.engineer.thinking import decisions_text

SERVER = "const app = express()\napp.listen(process.env.PORT || 4100)\n"


@pytest.fixture
def dossier() -> ProjectDossier:
    return build_dossier(
        name="shop",
        files=[
            ProjectFile("server.js", len(SERVER), "h1", SERVER),
            ProjectFile("package.json", 10, "h2", '{"name":"shop"}'),
            ProjectFile("deploy/old.yaml", 10, "h3", "token: x", redacted=True),
        ],
    )


def _consultation(**changes: Any) -> Consultation:
    asked = ("target", "packaging", "scaling", "recovery")
    base: dict[str, Any] = {
        "understanding": {
            "summary": "An Express shop API with one process.",
            "services": [{"name": "api", "kind": "api", "runs_with": "node server.js", "port": 4100}],
        },
        "questions": [
            {
                "id": topic,
                "topic": topic,
                "ask": f"What about {topic}?",
                "why": "because",
                "kind": "one",
                "options": [{"id": "a", "label": "On your own computer"}, {"id": "b", "label": "On AWS Fargate"}],
                "recommended": ["a"],
                "evidence": [{"path": "server.js", "quote": "app.listen(process.env.PORT || 4100)"}],
            }
            for topic in asked
        ],
        "settled": [{"topic": t, "decision": "nothing", "because": "not needed"} for t in TOPICS if t not in asked],
    }
    base.update(changes)
    return Consultation.model_validate(base)


def test_a_complete_consultation_is_accepted(dossier: ProjectDossier) -> None:
    assert consultation_problems(_consultation(), dossier) == []


def test_a_topic_nobody_thought_about_is_named(dossier: ProjectDossier) -> None:
    c = _consultation()
    c.settled = [s for s in c.settled if s.topic != "data"]
    assert any("data" in p for p in consultation_problems(c, dossier))


def test_where_to_run_scaling_and_recovery_are_asked_and_not_decided_for_the_user(dossier: ProjectDossier) -> None:
    c = _consultation()
    c.questions = [q for q in c.questions if q.topic != "scaling"]
    c.settled.append(c.settled[0].model_copy(update={"topic": "scaling"}))
    assert any("scaling" in p and "ask" in p for p in consultation_problems(c, dossier))


def test_every_place_is_always_on_offer_and_several_can_be_chosen(dossier: ProjectDossier) -> None:
    """Models leave them out, and asking again for that alone would cost one of the few requests a free key has a day."""
    c = _consultation()
    where = c.questions[0]
    where.options[0].label, where.options[1].label = "A platform such as Render", "A rented server"
    where.options[1].detail = "For example at AWS."
    assert consultation_problems(c, dossier) == []
    offered = ground_consultation(c, dossier, connected={"vercel"}).questions[0]
    assert offered.kind == "many"
    assert [o.label for o in offered.options] == [
        "Your own computer, in Docker",
        "Vercel",
        "Cloudflare Pages",
        "A GitHub repository",
        "A large cloud: AWS, Google Cloud or Azure",
        "A platform such as Render",
        "A rented server",
    ]
    details = {o.label: o.detail for o in offered.options}
    assert "Vercel is connected." in details["Vercel"]
    assert "You connect Cloudflare first" in details["Cloudflare Pages"]
    assert "that part cannot run there" in details["Cloudflare Pages"], "this project has a server"
    assert offered.recommended == where.recommended and len({o.id for o in offered.options}) == 7

    where.options[0].label, where.options[1].label = "This machine, with Docker", "Google Cloud Run"
    again = ground_consultation(c, dossier).questions[0].options
    assert [o.label for o in again][:1] == ["This machine, with Docker"] and len(again) == 5, (
        "it was thought of already"
    )
    where.options[0].label = "Your computer"
    named = ground_consultation(c, dossier).questions[0].options[0].label
    assert named == "Your computer, in Docker", "people look for the word"
    c.understanding.services[0].kind = "library"
    where.options[0].label = "npm"
    assert len(ground_consultation(c, dossier).questions[0].options) == 2, "a library runs nowhere"


def test_the_places_the_user_named_are_chosen_already(dossier: ProjectDossier) -> None:
    c = _consultation()
    c.questions[0].options[0].label = "Vercel, with its own build"
    c.questions[0].options[0].id = "vercel_own"
    where = ground_consultation(
        c, dossier, wish="to vercel and docker on my pc, push to github as shop, also cloudflare"
    ).questions[0]
    assert (
        where.recommended == ["computer", "vercel_own", "cloudflare", "github"]
        and where.because == "That is what you said."
    )
    answers = fill_recommended([where], {})
    assert chosen_places([where], answers) == ["computer", "vercel", "cloudflare", "github"]
    said = {where.id: Answer(choice=["vercel_own"], text="and on my own pc")}
    assert chosen_places([where], said) == ["computer", "vercel"]


def test_a_library_is_not_asked_about_autoscaling(dossier: ProjectDossier) -> None:
    c = _consultation()
    c.understanding.services[0].kind = "library"
    c.questions = [q for q in c.questions if q.topic == "target"]
    for topic in ("packaging", "scaling", "recovery"):
        c.settled.append(c.settled[0].model_copy(update={"topic": topic}))
    assert consultation_problems(c, dossier) == []


@pytest.mark.parametrize(
    ("change", "said"),
    [
        ({"recommended": ["zzz"]}, "zzz"),
        ({"recommended": []}, "recommend"),
        ({"options": []}, "needs options"),
        ({"options": [{"id": "a", "label": "A"}, {"id": "a", "label": "B"}]}, "twice"),
        ({"only_if": {"question": "nothing", "any_of": ["a"]}}, "nothing"),
        ({"id": "packaging"}, "twice"),
    ],
)
def test_a_question_that_cannot_be_answered_is_sent_back(
    dossier: ProjectDossier, change: dict[str, Any], said: str
) -> None:
    raw = _consultation().model_dump()
    raw["questions"][0].update(change)
    problems = consultation_problems(Consultation.model_validate(raw), dossier)
    assert any(said in p for p in problems), problems


def test_where_the_code_allows_one_good_answer_the_user_still_hears_of_it(dossier: ProjectDossier) -> None:
    """They agree, or say it in their own words. Seen live: an app that keeps its data in a file may only run once."""
    raw = _consultation().model_dump()
    raw["questions"][2].update(options=[{"id": "once", "label": "One copy"}], recommended=[])
    only = Consultation.model_validate(raw)
    assert consultation_problems(only, dossier) == []
    assert ground_consultation(only, dossier).questions[2].recommended == ["once"]


def test_evidence_gets_its_line_and_an_invented_quote_is_removed(dossier: ProjectDossier) -> None:
    raw = _consultation().model_dump()
    raw["questions"][0]["evidence"].append({"path": "server.js", "quote": "app.listen(9999)"})
    grounded = ground_consultation(Consultation.model_validate(raw), dossier)
    assert [(e.path, e.line) for e in grounded.questions[0].evidence] == [("server.js", 2)]


# ── answers ──────────────────────────────────────────────────────────────────


def _questions() -> Any:
    raw = _consultation().model_dump()["questions"][:2]
    raw[1]["only_if"] = {"question": "target", "any_of": ["b"]}
    return Consultation.model_validate(_consultation().model_dump() | {"questions": raw}).questions


def test_a_question_is_put_only_when_an_earlier_answer_makes_it_matter() -> None:
    questions = _questions()
    assert [q.id for q in applicable_questions(questions, {})] == ["target"]
    assert [q.id for q in applicable_questions(questions, {"target": Answer(choice=["b"])})] == ["target", "packaging"]


def test_letting_the_engineer_decide_takes_every_recommendation_and_keeps_what_the_user_said() -> None:
    questions = _questions()
    questions[0].recommended = ["b"]  # the place that is chosen here
    filled = fill_recommended(questions, {"target": Answer(choice=["b"])})
    assert filled["target"].by == "user"
    assert filled["packaging"].choice == ["a"] and filled["packaging"].by == "engineer"


def _domain(*recommended: str) -> Any:
    ask = {"id": "domain", "topic": "exposure", "ask": "Which domain?", "why": "x", "kind": "text"}
    return _consultation(questions=[ask | {"recommended": list(recommended)}])


def test_what_only_the_user_knows_may_stay_empty_and_is_never_made_up(dossier: ProjectDossier) -> None:
    """The first live run of an ML project planned for `flower-model.example.com`, a domain nobody owns."""
    [asked] = ground_consultation(_domain("flower-model.example.com", "<your-domain>"), dossier).questions
    assert asked.recommended == []
    [kept] = ground_consultation(_domain("eu-central-1"), dossier).questions
    assert kept.recommended == ["eu-central-1"]

    assert answer_problems([asked], {}) == []
    given = fill_recommended([asked], {})
    assert (given["domain"].by, given["domain"].text) == ("engineer", ""), (
        "the page shows it, so it is no place for a hint"
    )
    for answers in ({}, given):
        assert "do without" in decisions_text([asked], answers, []).lower()


def test_an_answer_has_to_be_one_of_the_options_or_the_users_own_words() -> None:
    questions = _questions()
    assert answer_problems(questions, {"target": Answer(choice=["a"])}) == []
    assert answer_problems(questions, {"target": Answer(text="our own servers in Pune")}) == []
    assert answer_problems(questions, {"target": Answer(choice=["zzz"])})
    assert answer_problems(questions, {"target": Answer(choice=["a", "b"])})
    assert answer_problems(questions, {})


# ── files ────────────────────────────────────────────────────────────────────


def _proposal(**changes: Any) -> FileProposal:
    base: dict[str, Any] = {
        "decisions": [],
        "files": [
            {
                "path": "deploy/api.Dockerfile",
                "purpose": "Builds the API image",
                "details": [{"id": "nonroot", "label": "Run as a non-root user"}],
                "fixes": ["dockerfile_present", "made_up"],
            }
        ],
        "delivery": [
            {
                "kind": "docker",
                "title": "Run it here",
                "files": ["deploy/api.Dockerfile"],
                "settings": {"context": ".", "container_port": 4100},
            }
        ],
    }
    base.update(changes)
    return FileProposal.model_validate(base)


def test_nothing_that_was_decided_is_forgotten(dossier: ProjectDossier) -> None:
    """Seen live: a pipeline was decided on, and the files came without one and with an excuse."""
    decided = {
        "cicd": Decision("Which system builds it?", "GitHub Actions"),
        "scaling": Decision("How many copies?", "One copy"),
    }

    def problems(*accounts: dict[str, Any]) -> list[str]:
        proposal = normalise_proposal(_proposal(decisions=accounts), dossier, finding_ids=set())
        return proposal_problems(proposal, dossier, decided=decided)

    one_copy = {"decision": "scaling", "without_file": "The step starts it once."}
    [forgotten] = problems(one_copy)
    assert "'cicd' (GitHub Actions)" in forgotten
    assert len(problems(one_copy, {"decision": "cicd"})) == 1, "an empty account is none"
    [absent] = problems(one_copy, {"decision": "cicd", "files": [".github/workflows/ship.yml"]})
    assert "'.github/workflows/ship.yml'" in absent
    done = {"files": ["./deploy/api.Dockerfile"]}
    assert problems(one_copy, {"decision": "cicd", **done}) == []
    in_words = {"decision": "[CICD] Which system builds it?", **done}, {"decision": "which system builds it? ", **done}
    assert all(problems(one_copy, one) == [] for one in in_words), "seen live: a model repeats the question instead"
    assert problems(one_copy, {"decision": "cicd", **done}, {"decision": "Is there anything else? " * 9}) == []


def test_an_image_that_is_built_for_aws_is_handed_to_the_module(dossier: ProjectDossier) -> None:
    def settled(*paths: str, first: Any = None, **settings: Any) -> tuple[list[dict[str, Any]], list[str]]:
        files = [{"path": p, "purpose": "p"} for p in ("infra/main.tf", *paths)]
        step = {"kind": "opentofu", "title": "Make it", "settings": {"directory": "infra", **settings}}
        steps = [first, step] if first else [step]
        proposal = normalise_proposal(_proposal(files=files, delivery=steps), dossier, finding_ids=set(), for_aws=True)
        images = [i.model_dump(exclude_none=True) for i in proposal.delivery[-1].settings.images]
        return images, proposal_problems(proposal, dossier)

    assert settled("Dockerfile") == ([{"name": "app", "dockerfile": "Dockerfile", "context": "."}], [])
    named = {"name": "web", "dockerfile": "Dockerfile", "context": "."}
    assert settled("Dockerfile", images=[named]) == ([named], [])
    to_github = {"kind": "github", "title": "Commit it", "files": ["Dockerfile", "infra/main.tf"]}
    assert settled("Dockerfile", first=to_github)[0] == [{"name": "app", "dockerfile": "Dockerfile", "context": "."}]
    here = {"kind": "docker", "title": "Run it here", "files": ["Dockerfile"]}
    assert settled("Dockerfile", first=here) == ([], []), "what is made in AWS may be something else, then"
    assert settled() == ([], []), "a website or a function needs none"
    for several in (("api/Dockerfile",), ("Dockerfile", "worker/Dockerfile")):
        images, [said] = settled(*several)
        assert images == [] and "settings.images" in said and several[-1] in said


def test_a_website_is_only_sent_where_there_is_one(dossier: ProjectDossier) -> None:
    """Seen live: outputs for a website were named in the plan of a server that has none."""

    def settled(*paths: str, **site: str) -> tuple[int, int, list[str]]:
        files = [{"path": p, "purpose": "p"} for p in ("infra/main.tf", *paths)]
        settings = {"directory": "infra", "sites": [{"bucket": "links_storage", **site}]}
        step = {"kind": "opentofu", "title": "Make it", "settings": settings}
        proposal = normalise_proposal(_proposal(files=files, delivery=[step]), dossier, finding_ids=set(), for_aws=True)
        made = proposal.delivery[0].settings
        return len(made.sites), len(made.images), proposal_problems(proposal, dossier)

    assert settled("Dockerfile") == (0, 1, [])
    assert settled(directory="public") == (1, 0, [])
    sites, _, [said] = settled()
    assert sites == 1 and "settings.sites" in said and "directory" in said


def test_a_file_may_have_any_name_and_unknown_finding_ids_are_dropped(dossier: ProjectDossier) -> None:
    proposal = normalise_proposal(_proposal(), dossier, finding_ids={"dockerfile_present"})
    assert proposal_problems(proposal, dossier) == []
    assert proposal.files[0].fixes == ["dockerfile_present"]


def test_whose_file_it_is_is_looked_up_as_well(dossier: ProjectDossier) -> None:
    """Seen live: a Dockerfile and a workflow were shown with the warning that they change the user's own code."""
    said = [
        *(
            (path, "application")
            for path in ("Dockerfile", ".dockerignore", ".github/workflows/ci.yml", ".env.example")
        ),
        *((path, "application") for path in ("infra/main.tf", "src/health.js")),
        ("server.js", "deployment"),
    ]
    files = [{"path": path, "kind": kind, "purpose": "p"} for path, kind in said]
    proposal = normalise_proposal(_proposal(files=files), dossier, finding_ids=set())
    assert [f.path for f in proposal.files if f.kind == "application"] == ["src/health.js", "server.js"]


def test_whether_a_file_exists_is_looked_up_rather_than_believed(dossier: ProjectDossier) -> None:
    raw = _proposal().model_dump()
    raw["files"].append(
        {"path": "server.js", "action": "create", "purpose": "adds a health route", "kind": "application"}
    )
    proposal = normalise_proposal(FileProposal.model_validate(raw), dossier, finding_ids=set())
    assert [f.action for f in proposal.files] == ["create", "replace"]


@pytest.mark.parametrize(
    ("file", "said"),
    [
        ({"path": "../x", "purpose": "p"}, "not inside the project"),
        ({"path": ".env", "purpose": "p"}, "credentials"),
        ({"path": "DEPLOY/API.dockerfile", "purpose": "p"}, "twice"),
        ({"path": "deploy/old.yaml", "purpose": "p"}, "secret"),
    ],
)
def test_a_file_that_cannot_be_written_is_sent_back(dossier: ProjectDossier, file: dict[str, Any], said: str) -> None:
    raw = _proposal().model_dump()
    raw["files"].append(file)
    proposal = normalise_proposal(FileProposal.model_validate(raw), dossier, finding_ids=set())
    assert any(said in p for p in proposal_problems(proposal, dossier))


@pytest.mark.parametrize(
    ("said", "files", "folder"),
    [
        (None, ["infra/main.tf", "infra/network.tf"], "infra"),
        (None, ["deploy/aws/main.tf", "deploy/aws/modules/web/main.tf"], "deploy/aws"),
        (None, ["main.tf"], "."),
        ("./infra/", ["infra/main.tf"], "infra"),
        ("infra/main.tf", ["infra/main.tf"], "infra"),
        ("terraform", ["infra/main.tf"], "infra"),
        (None, ["staging/main.tf", "production/main.tf"], None),
    ],
)
def test_the_folder_of_a_module_is_known_from_its_files(
    dossier: ProjectDossier, said: str | None, files: list[str], folder: str | None
) -> None:
    """Seen live: a model forgot to name it three times in a row, and nothing was left of the day's free requests."""
    step = {"kind": "opentofu", "title": "Make it in AWS", "settings": {"directory": said}}
    raw = _proposal(files=[{"path": p, "purpose": "infrastructure"} for p in files], delivery=[step])
    proposal = normalise_proposal(raw, dossier, finding_ids=set())
    assert proposal.delivery[0].settings.directory == folder
    assert bool(proposal_problems(proposal, dossier)) is (folder is None)


def test_a_module_for_aws_is_carried_out_as_one_even_when_nobody_said_so(dossier: ProjectDossier) -> None:
    def cloud(title: str, for_aws: bool) -> str | None:
        step = {"kind": "opentofu", "title": title, "settings": {"directory": "infra"}}
        raw = _proposal(files=[{"path": "infra/main.tf", "purpose": "p"}], delivery=[step])
        settled = normalise_proposal(raw, dossier, finding_ids=set(), for_aws=for_aws)
        return settled.delivery[0].settings.cloud

    assert cloud("Make the infrastructure", True) == "aws"
    assert cloud("Make the infrastructure", False) is None
    assert cloud("Make the DNS records at Cloudflare", True) is None


@pytest.mark.parametrize(
    ("step", "said"),
    [
        ({"kind": "docker", "title": "t", "files": ["nope.Dockerfile"]}, "nope.Dockerfile"),
        ({"kind": "docker", "title": "t", "files": []}, "names no file"),
        ({"kind": "compose", "title": "t", "files": []}, "names no file"),
        ({"kind": "docker", "title": "t", "files": ["server.js"], "settings": {"volumes": ["data"]}}, "'data'"),
        ({"kind": "docker", "title": "t", "files": ["server.js"], "settings": {"volumes": ["d:/data"]}}, "'d:/data'"),
        ({"kind": "opentofu", "title": "t"}, "directory"),
        ({"kind": "helm", "title": "t"}, "directory"),
        (
            {"kind": "kubernetes", "title": "t", "files": ["server.js"], "settings": {"environment": ["DB_URL"]}},
            "needs settings.secret",
        ),
        (
            {"kind": "kubernetes", "title": "t", "files": ["server.js"], "settings": {"secret": "Shop_Values"}},
            "not a name Kubernetes accepts",
        ),
    ],
)
def test_a_delivery_step_that_could_not_run_is_sent_back(
    dossier: ProjectDossier, step: dict[str, Any], said: str
) -> None:
    problems = proposal_problems(normalise_proposal(_proposal(delivery=[step]), dossier, finding_ids=set()), dossier)
    assert any(said in p for p in problems), problems


@pytest.mark.parametrize(
    ("recommended", "detail", "says"),
    [
        ("b", "About 15 dollars a month.", "recommends 'On AWS Fargate'"),
        ("a", "About 15 dollars a month.", "has to say that it waits"),
        ("a", "It has to wait until AWS has activated the account.", ""),
    ],
)
def test_nobody_is_sent_where_their_account_cannot_go(
    dossier: ProjectDossier, recommended: str, detail: str, says: str
) -> None:
    c = _consultation()
    for question in c.questions:
        question.options[1].detail, question.recommended = detail, [recommended]
    assert consultation_problems(c, dossier) == []
    found = consultation_problems(c, dossier, closed=("ECS", "Fargate", "RDS"))
    assert all(says in one for one in found) and len(found) == (4 if says else 0), found


def test_every_part_that_runs_is_started(dossier: ProjectDossier) -> None:
    """Seen live: a Django project with a worker, a queue and a database was planned as one container."""
    parts = [
        Service(name="Web", kind="web", runs_with="python manage.py runserver"),
        Service(name="Worker", kind="worker", runs_with="celery -A clinic worker"),
        Service(name="Tools", kind="library"),
    ]
    [forgotten] = proposal_problems(_proposal(), dossier, parts=parts)
    assert (
        "starts 1 container" in forgotten and "Web" in forgotten and "Worker" in forgotten and "Tools" not in forgotten
    )
    assert proposal_problems(_proposal(), dossier, parts=parts[:1]) == []
    same = [Service(name=n, kind=k, runs_with="next start") for n, k in (("Pages", "web"), ("Routes", "api"))]
    assert proposal_problems(_proposal(), dossier, parts=same) == [], "one program that does both"
    whole = {"kind": "compose", "title": "Start all of it", "files": ["compose.yaml"], "settings": {}}
    file = {"path": "compose.yaml", "purpose": "Starts every part"}
    assert proposal_problems(_proposal(files=[file], delivery=[whole]), dossier, parts=parts) == []


def test_only_what_was_left_to_the_engineer_is_decided_anew(dossier: ProjectDossier) -> None:
    decided = {
        "target": Decision("Where?", "Your own computer"),
        "data": Decision("Which database?", "Managed PostgreSQL", left=True),
    }
    done = {"files": ["deploy/api.Dockerfile"]}
    anew = {"decision": "data", "instead": "PostgreSQL in a container beside the application.", **done}
    fine = _proposal(decisions=[{"decision": "target", **done}, anew])
    assert proposal_problems(fine, dossier, decided=decided) == []
    assert decided_anew(fine, decided) == {
        "data": Answer(text="PostgreSQL in a container beside the application.", by="engineer")
    }
    over_their_head = _proposal(decisions=[{"decision": "target", "instead": "Render", **done}, anew])
    [said] = proposal_problems(over_their_head, dossier, decided=decided)
    assert "'target'" in said and "the user chose it themselves" in said
    assert "target" not in decided_anew(over_their_head, decided)


def test_on_ones_own_computer_nothing_is_rented_unless_the_user_said_so(dossier: ProjectDossier) -> None:
    """Seen live, twice: the application at home, and its database at a provider nobody had an account with."""
    done = {"files": ["deploy/api.Dockerfile"]}

    def problems(choice: str, *, left: bool = True, at_home: bool = True, **account: Any) -> list[str]:
        decided = {"data": Decision("Which database?", choice, left=left)}
        proposal = _proposal(decisions=[{"decision": "data", **done, **account}])
        return proposal_problems(proposal, dossier, decided=decided, at_home=at_home)

    for rented in ("Managed PostgreSQL (e.g., Render/Railway)", "External managed PostgreSQL (e.g. Supabase, Neon)"):
        [said] = problems(rented)
        assert "`instead`" in said and "their own computer" in said
        assert problems(rented, instead="PostgreSQL in a container beside it.") == []
        assert problems(rented, left=False) == [], "the user chose it"
        assert problems(rented, at_home=False) == []
    assert problems("PostgreSQL in a container") == [] and problems("Automatic restarts") == []


def test_where_somebody_wants_it_is_read_from_their_answer() -> None:
    questions = _consultation().questions
    assert is_at_home(questions, {"target": Answer(choice=["a"])})
    assert not is_at_home(questions, {"target": Answer(choice=["b"])})
    assert not is_at_home(questions, {"target": Answer(choice=["a", "b"])}), "one of two places is somewhere else"
    assert not is_at_home(questions, {})


def test_another_place_than_the_recommended_one_leaves_the_rest_open(dossier: ProjectDossier) -> None:
    """Seen live: serverless scaling and a rented database were kept as decisions for somebody's own computer."""
    questions = _consultation().questions
    for there in (Answer(choice=["b"]), Answer(text="on my brother's server")):
        filled = fill_recommended(questions, {"target": there})
        assert filled["target"] == there
        assert filled["scaling"] == Answer(text=STILL_OPEN, by="engineer")
        assert answer_problems(questions, filled) == []
    chosen = fill_recommended(questions, {"target": Answer(choice=["b"]), "scaling": Answer(choice=["a"])})
    assert chosen["scaling"].choice == ["a"], "what the user chose stays"
    assert fill_recommended(questions, {})["scaling"].choice == ["a"], "at the recommended place it all fits"

    told = decisions_text(questions, filled, [], ids=True)
    assert "[scaling]" in told and "It is open" in told and "On AWS Fargate" in told, (
        "what was thought of is still known"
    )
    decided = to_carry_out(questions, filled)
    done = {"files": ["deploy/api.Dockerfile"]}
    answered = [{"decision": d, "instead": f"One copy, {d}.", **done} for d in ("packaging", "scaling", "recovery")]
    whole = _proposal(decisions=[{"decision": "target", **done}, *answered])
    assert proposal_problems(whole, dossier, decided=decided) == []
    assert decided_anew(whole, decided)["scaling"].text == "One copy, scaling."
    bare = _proposal(decisions=[{"decision": "target", **done}, *answered[:2], {"decision": "recovery", **done}])
    [said] = proposal_problems(bare, dossier, decided=decided)
    assert "'recovery'" in said and "is open" in said and "`instead`" in said
    short = _proposal(decisions=[{"decision": "target", **done}, *({**a, "files": []} for a in answered)])
    assert proposal_problems(short, dossier, decided=decided) == [], "a decision made now needs no second account"


def test_nobody_is_asked_for_the_address_of_what_is_started_for_them(dossier: ProjectDossier) -> None:
    """Seen live: ForgeOps starts the MongoDB, and asked its owner for MONGO_URI, a value nobody had."""

    def problems(*names: str, kind: str = "compose", **decided: Decision) -> list[str]:
        path = "compose.yaml" if kind == "compose" else "Dockerfile"
        file = {"path": path, "purpose": "Starts every part"}
        settings = {"environment": list(names), "container_port": 80 if kind == "docker" else None}
        step = {"kind": kind, "title": "Start it", "files": [path], "settings": settings}
        done = [{"decision": one, "files": [path]} for one in decided]
        proposal = _proposal(files=[file], delivery=[step], decisions=done)
        return proposal_problems(proposal, dossier, decided=decided)

    [said] = problems("MONGO_URI", "JWT_SECRET", "REDIS_URL", "DATABASE_URL")
    assert "MONGO_URI, REDIS_URL, DATABASE_URL" in said and "JWT_SECRET" not in said
    assert problems("JWT_SECRET", "POSTGRES_PASSWORD", "WEBHOOK_URL", "S3_ENDPOINT_URL") == []
    [alone] = problems("MONGO_URI", kind="docker")
    assert "the address of something nobody runs here" in alone and "kind compose" in alone
    theirs = Decision("Where is the database?", "MongoDB Atlas, managed", left=False)
    assert problems("MONGO_URI", data=theirs) == [], "they have one with somebody else"


def test_one_place_that_cannot_run_it_does_not_keep_it_from_the_others(dossier: ProjectDossier) -> None:
    """Real Gemini planned nothing at all for four places, because Cloudflare Pages cannot run a server."""
    conflict = {"what": "Cloudflare Pages cannot run the route handlers.", "instead": "Choose Vercel."}
    refused = _proposal(impossible=[conflict], files=[], delivery=[])
    [problem] = proposal_problems(refused, dossier, places=["computer", "cloudflare"])
    assert "name Cloudflare Pages in `left_out`" in problem and "chose this computer, with Docker" in problem
    assert proposal_problems(refused, dossier, places=["cloudflare"]) == [], "there is no other place"

    left = [{"what": "Cloudflare Pages", "because": "It runs no server, and this project needs one."}]
    assert proposal_problems(_proposal(left_out=left), dossier, places=["computer", "cloudflare"]) == []
    [forgotten] = proposal_problems(_proposal(), dossier, places=["computer", "vercel"])
    assert "the user wants it on Vercel as well" in forgotten


def test_a_compose_file_that_no_step_starts_is_a_mistake(dossier: ProjectDossier) -> None:
    files = [
        {"path": "deploy/api.Dockerfile", "purpose": "Builds it"},
        {"path": "compose.yaml", "purpose": "The API and its database"},
    ]
    [problem] = proposal_problems(_proposal(files=files), dossier)
    assert "'compose.yaml' is written and no step starts it" in problem
    steps = [{"kind": "compose", "title": "Start both", "files": ["compose.yaml", "deploy/api.Dockerfile"]}]
    assert proposal_problems(_proposal(files=files, delivery=steps), dossier) == []


def test_a_build_folder_of_a_server_is_no_website_for_cloudflare(dossier: ProjectDossier) -> None:
    """Seen live: the folder `.next` of an application with a server was planned for Cloudflare Pages."""

    def problems(**site: str) -> list[str]:
        step = {"kind": "cloudflare", "title": "Publish it", "files": [], "settings": {"sites": [site]}}
        files = [{"path": "deploy/api.Dockerfile", "purpose": "Builds it"}]
        return proposal_problems(_proposal(files=files, delivery=[step]), dossier)

    [source] = problems(directory="web")
    assert "no index.html" in source and "`left_out`" in source
    [server] = problems(dockerfile="deploy/api.Dockerfile", path="/app/.next")
    assert ".next" in server and "`left_out`" in server
    assert problems(dockerfile="deploy/api.Dockerfile", path="/app/out") == []


def test_nothing_is_published_where_nobody_asked_for_it(dossier: ProjectDossier) -> None:
    """Seen live: "clone it from GitHub, deploy it here" was planned with a commit to that repository."""
    github = {"kind": "github", "title": "Commit the files", "files": []}
    proposal = _proposal(delivery=[*_proposal().model_dump()["delivery"], github])
    [said] = proposal_problems(proposal, dossier, places=["computer"])
    assert "goes to GitHub" in said and "nobody chose" in said
    assert proposal_problems(proposal, dossier, places=["computer", "github"]) == []
    assert proposal_problems(proposal, dossier) == [], "without an answer there is nothing to hold it against"
