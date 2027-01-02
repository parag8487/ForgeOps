# SPDX-License-Identifier: Apache-2.0
"""A second project of the same person, and the click that lets their computer go on with it.

Runs inside the backend container, like `seed_host_apply.py`, and for the same reason: the route wants somebody who signed in.
The route itself is called, with everything that is behind it, and a real agent on the computer outside answers.

    docker compose exec -T backend python /tmp/take_over_host.py <user-id> <folder on the computer>
"""

from __future__ import annotations

import asyncio
import json
import sys
import uuid

from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from src.auth.dependencies import require_principal
from src.auth.models import UserRole
from src.auth.principal import Principal
from src.main import create_app


async def main(user_id: uuid.UUID, folder: str) -> int:
    app = create_app()
    async with app.router.lifespan_context(app):
        project_id = uuid.uuid4()
        async with app.state.sessionmaker() as session:
            row = (await session.execute(text("SELECT email, idp_subject FROM users WHERE id = :u"), {"u": user_id})).one()
            await session.execute(
                text("INSERT INTO projects (id, name, path) VALUES (:id, :name, :path)"),
                {"id": project_id, "name": f"second-{project_id.hex[:8]}", "path": folder},
            )
            await session.commit()
        person = Principal.for_user(user_id=user_id, subject=row.idp_subject, email=row.email, role=UserRole.ADMIN)
        app.dependency_overrides[require_principal] = lambda: person
        async with AsyncClient(transport=ASGITransport(app), base_url="http://inside", timeout=60) as http:
            address = f"/api/v1/projects/{project_id}/computer"
            offered = (await http.get(address)).json().get("computer")
            if offered is None:
                print("no computer is offered for the second project")
                return 1
            answer = await http.post(address, json={"device_id": offered["device_id"]})
        if answer.status_code != 200:
            print(f"the hand-over was refused: {answer.status_code} {answer.text}")
            return 1
        print(json.dumps({"project_id": str(project_id), "user_id": str(user_id), "platform": offered["platform"]}))
    return 0


async def remove(user_id: uuid.UUID, project_id: str) -> int:
    """What the button "Remove" on the page Your computers does."""
    app = create_app()
    async with app.router.lifespan_context(app):
        async with app.state.sessionmaker() as session:
            person = (await session.execute(text("SELECT email, idp_subject FROM users WHERE id = :u"), {"u": user_id})).one()
            device = await session.scalar(
                text("SELECT id FROM agent_devices WHERE project_id = :p AND status = 'active'"), {"p": project_id}
            )
        app.dependency_overrides[require_principal] = lambda: Principal.for_user(
            user_id=user_id, subject=person.idp_subject, email=person.email, role=UserRole.ADMIN
        )
        async with AsyncClient(transport=ASGITransport(app), base_url="http://inside", timeout=60) as http:
            answer = await http.request("DELETE", f"/api/v1/agents/{device}", json={"reason": "no longer used"})
        print(f"removed: {answer.status_code} {answer.text}")
        return 0 if answer.status_code < 300 else 1


if __name__ == "__main__":
    if sys.argv[1] == "remove":
        raise SystemExit(asyncio.run(remove(uuid.UUID(sys.argv[2]), sys.argv[3])))
    raise SystemExit(asyncio.run(main(uuid.UUID(sys.argv[1]), sys.argv[2])))
