"""H02/H04 direct and linked-SOP contract evidence checks."""

from core.store import encoded
from tests.test_employment import upload as employee_upload
from tests.test_flows import active, cmd, completion, employee, post, tasks
from tests.test_labor_contracts import link, signed_for
from tests.test_workflow_evidence import put_file
from tests.test_workflows import action, case, complete, template


def test_direct_onboarding_records_missing_contract_exception(client):
    person = employee(client)
    listing = client.get(f"/api/people/employment/{person['id']}/labor-contracts").json()
    assert listing["readiness"]["status"] == "missing"
    person = tasks(client, person)
    active = post(client, f"/api/people/records/{person['id']}/activate",
                  cmd(person, confirmed=True, note="虚构劳动合同原件待补收，已如实登记在职事实"))
    assert active["data"]["status"] == "active"
    assert active["data"]["labor_review"]["exception"] is True
    assert active["data"]["labor_review"]["via"] == "employee-form"
    assert any("劳动合同" in item["message"] for item in client.get("/api/people/checks").json())
    legal, _ = signed_for(client, active)
    link(client, active, legal)
    assert not any("劳动合同" in item["message"] for item in client.get("/api/people/checks").json())


def test_direct_departure_waits_for_linked_contract_result(client):
    person = employee(client)
    legal, _ = signed_for(client, person, end="2026-09-14")
    linked = link(client, person, legal, end="2026-09-14")
    person = tasks(client, person)
    person = post(client, f"/api/people/records/{person['id']}/activate", completion(person))
    assert person["data"]["labor_review"]["status"] == "current"
    person = post(client, f"/api/people/records/{person['id']}/depart",
                  cmd(person, end="2026-09-14", confirmed=True))
    person = tasks(client, person)
    listing = client.get(f"/api/people/employment/{person['id']}/labor-contracts").json()
    assert listing["readiness"]["status"] == "end_pending"
    from tests.test_offboarding_settlement import reviewed, check
    reviewed(client, person)
    assert check(client, person)['ready']
    post(client, f"/api/people/records/{person['id']}/finish", completion(person), 409)
    person = employee_upload(client, person)
    post(client, f"/api/people/labor-contracts/{linked['id']}/end",
         cmd(linked, result="expired", effective_on="2026-09-14",
             reason="已核对虚构到期终止原件", evidence_ids=person["data"]["originals"][-1:],
             confirmed=True))
    # The new employee original changes its version, invalidating the old review.
    assert not check(client, person)['review_current']
    reviewed(client, person)
    assert check(client, person)['ready']
    finished = post(client, f"/api/people/records/{person['id']}/finish", completion(person))
    assert finished["data"]["status"] == "departed"
    assert finished["data"]["labor_review"]["status"] == "ended"


def test_changed_signed_original_blocks_direct_activation(client, setup):
    person = employee(client)
    legal, original_id = signed_for(client, person)
    link(client, person, legal)
    person = tasks(client, person)
    store = setup[1].state.domains["legal"].store
    with store.connect() as db:
        original = store.get(original_id, db)
        original["data"]["content_base64"] = "YnJva2Vu"
        db.execute("UPDATE records SET data=? WHERE id=?", (encoded(original["data"]), original_id))
    post(client, f"/api/people/records/{person['id']}/activate", completion(person), 409)
    assert setup[1].state.domains["people_admin"].people.get(person["id"])["data"]["status"] == "onboarding"


def test_linked_sop_rechecks_contract_after_review(client, setup):
    person = employee(client)
    legal, original_id = signed_for(client, person)
    link(client, person, legal)
    starter = next(item["definition"] for item in client.get("/api/workflows/people/linked-templates").json()
                   if item["definition"]["code"] == "B-07-LINKED")
    base = "/api/workflows/people"
    flow = case(client, template(client, base, starter), base, subject_id=person["id"])
    for field in ("original", "contract", "accounts"):
        flow = put_file(client, flow, field, base)
    for step in ("documents", "arrangements", "accounts", "labor_review"):
        flow = complete(client, flow, step, base)
    receipt = flow["data"]["steps"]["labor_review"]["result"]["business"]
    assert receipt["observational"] and receipt["assessment"]["status"] == "current"
    assert "labor_review" not in setup[1].state.domains["people_admin"].people.get(person["id"])["data"]
    store = setup[1].state.domains["legal"].store
    with store.connect() as db:
        original = store.get(original_id, db)
        original["data"]["content_base64"] = "YnJva2Vu"
        db.execute("UPDATE records SET data=? WHERE id=?", (encoded(original["data"]), original_id))
    complete(client, flow, "activate", base, status=409)
    assert setup[1].state.domains["people_admin"].people.get(person["id"])["data"]["status"] == "onboarding"


def test_linked_sop_requires_new_review_when_missing_contract_is_later_linked(client, setup):
    person = employee(client)
    starter = next(item["definition"] for item in client.get("/api/workflows/people/linked-templates").json()
                   if item["definition"]["code"] == "B-07-LINKED")
    base = "/api/workflows/people"
    flow = case(client, template(client, base, starter), base, subject_id=person["id"])
    for field in ("original", "contract", "accounts"):
        flow = put_file(client, flow, field, base)
    for step in ("documents", "arrangements", "accounts", "labor_review"):
        flow = complete(client, flow, step, base)
    old_review = flow["data"]["steps"]["labor_review"]["result"]["business"]["assessment"]
    assert old_review["status"] == "missing"
    legal, _ = signed_for(client, person)
    person = setup[1].state.domains["people_admin"].people.get(person["id"])
    link(client, person, legal)
    complete(client, flow, "activate", base, status=409)
    flow = action(client, flow, "reopen_step", base, step="labor_review")
    flow = complete(client, flow, "labor_review", base)
    flow = complete(client, flow, "activate", base)
    current = setup[1].state.domains["people_admin"].people.get(person["id"])
    assert current["data"]["status"] == "active"
    assert current["data"]["labor_review"]["status"] == "current"


def test_linked_departure_requires_recorded_contract_end(client, setup):
    person = active(client)
    legal, _ = signed_for(client, person, end="2026-09-14")
    linked = link(client, person, legal, end="2026-09-14")
    person = employee_upload(client, person)
    starter = next(item["definition"] for item in client.get("/api/workflows/people/linked-templates").json()
                   if item["definition"]["code"] == "B-09-LINKED")
    base = "/api/workflows/people"
    flow = case(client, template(client, base, starter), base,
                subject_id=person["id"], materials={"end": "2026-09-14"})
    for field in ("handover", "accounts", "archive"):
        flow = put_file(client, flow, field, base)
    for step in ("depart", "handover", "accounts", "archive"):
        flow = complete(client, flow, step, base)
    complete(client, flow, "labor_review", base, status=409)
    post(client, f"/api/people/labor-contracts/{linked['id']}/end",
         cmd(linked, result="expired", effective_on="2026-09-14",
             reason="已核对虚构到期终止原件", evidence_ids=person["data"]["originals"][-1:],
             confirmed=True))
    flow = complete(client, flow, "labor_review", base)
    from tests.test_offboarding_settlement import reviewed, check
    current = setup[1].state.domains["people_admin"].people.get(person["id"])
    reviewed(client, current)
    assert check(client, current)['ready']
    complete(client, flow, "finish", base)
    current = setup[1].state.domains["people_admin"].people.get(person["id"])
    assert current["data"]["status"] == "departed"
    assert current["data"]["labor_review"]["status"] == "ended"


def test_departure_date_difference_is_explicit_exception_not_a_matched_end(client):
    person = active(client)
    legal, _ = signed_for(client, person, end="2026-09-14")
    linked = link(client, person, legal, end="2026-09-14")
    person = employee_upload(client, person)
    post(client, f"/api/people/labor-contracts/{linked['id']}/end",
         cmd(linked, result="expired", effective_on="2026-09-14",
             reason="已核对虚构到期终止原件", evidence_ids=person["data"]["originals"][-1:],
             confirmed=True))
    person = post(client, f"/api/people/records/{person['id']}/depart",
                  cmd(person, end="2026-09-10", confirmed=True))
    person = tasks(client, person)
    review = client.get(f"/api/people/employment/{person['id']}/labor-contracts").json()["readiness"]
    assert review["status"] == "date_mismatch" and review["exception"]
    from tests.test_offboarding_settlement import reviewed, check
    reviewed(client, person)
    assert check(client, person)['ready']
    finished = post(client, f"/api/people/records/{person['id']}/finish",
                    cmd(person, confirmed=True, note="虚构离职日期与合同终止日期不同，已记录后续核对"))
    assert finished["data"]["labor_review"]["status"] == "date_mismatch"


def test_departure_date_difference_does_not_hide_changed_signing_source(client, setup):
    person = active(client)
    legal, original_id = signed_for(client, person, end="2026-09-14")
    linked = link(client, person, legal, end="2026-09-14")
    person = employee_upload(client, person)
    post(client, f"/api/people/labor-contracts/{linked['id']}/end",
         cmd(linked, result="expired", effective_on="2026-09-14",
             reason="已核对虚构到期终止原件", evidence_ids=person["data"]["originals"][-1:],
             confirmed=True))
    person = post(client, f"/api/people/records/{person['id']}/depart",
                  cmd(person, end="2026-09-10", confirmed=True))
    person = tasks(client, person)
    store = setup[1].state.domains["legal"].store
    with store.connect() as db:
        original = store.get(original_id, db)
        original["data"]["content_base64"] = "YnJva2Vu"
        db.execute("UPDATE records SET data=? WHERE id=?", (encoded(original["data"]), original_id))
    review = client.get(f"/api/people/employment/{person['id']}/labor-contracts").json()["readiness"]
    assert review["status"] == "source_changed" and not review["ready"]
    post(client, f"/api/people/records/{person['id']}/finish",
         cmd(person, confirmed=True, note="来源已变化，不能按旧终止记录办结"), 409)
    assert setup[1].state.domains["people_admin"].people.get(person["id"])["data"]["status"] == "offboarding"
