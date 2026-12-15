import os
import io
import hashlib
import hmac
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent))
os.environ["LEARNING_DIR"] = str(Path(__file__).parent.parent / "learning")
import server  # noqa: E402


def probe(fixed=True, durable=True):
    return {"fixed": fixed, "durable": durable, "git_revision": "abc123",
            "other_application_healthy": True,
            "status": {"health": {"status": "Healthy"}, "sync": {"status": "Synced", "revision": "abc123"}}}


def session(name="missing-configmap", mode="challenge"):
    return {"id": "test", "run_id": "run-test", "mode": mode,
            "pack": server.PACKS[name], "application": "shop-web-prod", "environment": "prod",
            "visited": set(), "passed": set(), "answers": {}, "actions": [], "last_sequence": 0,
            "note": None, "feedback": None}


class LearningServiceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        server.load_packs()
        server.log_event = lambda *args: None

    def test_pack_contracts_and_targets(self):
        self.assertEqual(len(server.PACKS), 14)
        self.assertIn("settings.repos", server.TARGETS)
        for pack in server.PACKS.values():
            self.assertTrue(pack["checks"])
            self.assertTrue(set(pack["targets"]).issubset(server.TARGETS))
            briefing = pack["briefing"]
            self.assertEqual(set(briefing), {"source", "headline", "summary"})
            self.assertLessEqual(len(briefing["summary"].split()), 16)
            for check in pack["checks"]:
                self.assertTrue(check["demo"]["look"].startswith("Look for"), pack["id"])
                self.assertLessEqual(len(check["demo"]["look"].split()), 16)
            for step in pack["checks"] + ([pack["repair"]] if pack["repair"] else []):
                copy = step["debrief"]
                self.assertTrue(copy["action"].startswith("We "))
                self.assertLessEqual(len(copy["action"].split()), 16)
                self.assertLessEqual(len(copy["finding"].split()), 16)

    def test_curriculum_starts_at_level_one_and_orientation_has_no_repair_step(self):
        self.assertEqual([item["level"] for item in server.CATALOG["levels"]], [1, 2, 3, 4, 5])
        self.assertEqual(min(pack["level"] for pack in server.PACKS.values()), 1)
        self.assertEqual(server.CATALOG["scenarios"][:2],
                         ["console-orientation", "console-unhealthy-version"])
        self.assertEqual([check["id"] for check in server.PACKS["console-orientation"]["checks"]],
                         ["application", "revision"])
        orientation = session(name="console-history", mode="guided")
        incident = session(name="missing-configmap", mode="guided")
        self.assertEqual(len(server.all_checks(orientation, probe())), len(orientation["pack"]["checks"]))
        self.assertEqual(len(server.all_checks(incident, probe())), len(incident["pack"]["checks"]) + 1)

    def test_next_scenario_follows_curriculum_order_across_level_boundaries(self):
        expected = {
            "console-orientation": "console-unhealthy-version",
            "console-history": "missing-configmap",
            "missing-configmap": "stuck-sync",
            "env-drift": "repo-auth",
            "repo-auth": None,
        }
        for current, following in expected.items():
            with self.subTest(current=current):
                view = server.build_session_view(session(name=current), {"state": "COMPLETED"}, probe(), False)
                self.assertEqual(view["next_scenario"], following)

        interleaved = server.CATALOG["scenarios"].copy()
        interleaved.insert(1, interleaved.pop(interleaved.index("missing-configmap")))
        with patch.dict(server.CATALOG, {"scenarios": interleaved}):
            view = server.build_session_view(session(name="console-orientation"), {"state": "COMPLETED"}, probe(), False)
            self.assertEqual(view["next_scenario"], "console-unhealthy-version")

    def test_briefing_and_next_step_explain_the_selected_environment(self):
        run = session(name="env-drift", mode="guided")
        run["environment"] = "staging"
        run["application"] = "shop-web-staging"
        view = server.build_session_view(run, {"state": "READY", "updated_at": "2026-10-05T12:00:00Z"},
                                         probe(False, False), False)
        self.assertEqual(view["run_updated_at"], "2026-10-05T12:00:00Z")
        self.assertIn("staging", view["briefing"]["summary"])
        self.assertIn("staging", view["next_check"]["action"])
        self.assertIn("healthy peer", view["next_check"]["reason"])
        self.assertNotIn("demonstration_answer", view["next_check"])
        self.assertNotIn("${", json.dumps(view["briefing"]))

    def test_demo_steps_name_the_view_and_why_its_evidence_matters(self):
        run = session(name="console-orientation", mode="demonstration")
        run["environment"] = "staging"
        run["application"] = "shop-web-staging"
        view = server.build_session_view(run, {"state": "READY"}, probe(), False)
        self.assertEqual(view["next_check"]["demo"], {
            "what": "Find and click shop-web-staging in Applications.",
            "look": "Look for the shop-web-staging card in Applications.",
            "why": "Its name and environment label identify the release we need to verify.",
        })
        self.assertNotIn("${", json.dumps(view["next_check"]["demo"]))
        places = ("applications", "header", "history and rollback", "tree", "manifest",
                  "sync status", "conditions", "repositories", "git", "terminal",
                  "deployment template", "repository url")
        for pack in server.PACKS.values():
            steps = server.all_checks(session(pack["id"]), probe())
            if pack["repair"]:
                steps.append(pack["repair"])
            for step in steps:
                copy = step["demo"]
                if step.get("target") == "apps.list" and step["id"] == "application":
                    self.assertIn("click", copy["what"].lower(), pack["id"])
                self.assertTrue(any(place in copy["what"].lower() for place in places),
                                f'{pack["id"]}: {copy["what"]}')
                self.assertLessEqual(len(copy["what"].split()), 16)
                self.assertLessEqual(len(copy["why"].split()), 16)

    def test_demo_opening_the_application_completes_the_first_check(self):
        run = session(name="console-orientation", mode="demonstration")
        server.record_action(run, {"sequence": 1, "type": "target_visited",
                                   "details": {"target": "apps.list"}}, probe())
        self.assertEqual(run["passed"], set())
        server.record_action(run, {"sequence": 2, "type": "target_visited",
                                   "details": {"target": "app.header", "application": "shop-web-prod"}}, probe())
        self.assertEqual(run["passed"], {"application"})
        self.assertEqual(server.next_check(run, probe())["id"], "revision")

        guided = session(name="console-orientation", mode="guided")
        server.record_action(guided, {"sequence": 1, "type": "target_visited",
                                      "details": {"target": "apps.list"}}, probe())
        server.record_action(guided, {"sequence": 2, "type": "target_visited",
                                      "details": {"target": "app.header", "application": "shop-web-prod"}}, probe())
        self.assertEqual(guided["passed"], set())

    def test_catalog_introduces_the_signal_without_naming_the_answer(self):
        catalog = {item["id"]: item for item in server.public_catalog()["scenarios"]}
        self.assertEqual(catalog["hmac-mismatch"]["title"],
                         "An encrypted value blocked the shop release")
        self.assertIn("production or staging", catalog["hmac-mismatch"]["brief"])
        self.assertNotIn("authentication", catalog["hmac-mismatch"]["brief"].lower())
        for name, item in catalog.items():
            with self.subTest(scenario=name):
                self.assertNotIn("the the", item["brief"].lower())
                view = server.build_session_view(session(name), {"state": "READY"}, probe(), False)
                self.assertEqual(view["scenario"]["title"], item["title"])
                self.assertEqual(view["briefing"]["headline"], item["title"])

    def test_unhealthy_release_requires_health_and_serving_revision(self):
        run = session(name="console-unhealthy-version", mode="demonstration")
        run["serving_revision"] = "baseline456"
        unhealthy = probe(False, False)
        unhealthy["status"]["health"]["status"] = "Progressing"
        run["passed"] = {"application"}
        health = server.next_check(run, unhealthy)
        self.assertEqual(health["id"], "health")
        self.assertEqual(health["demonstration_answer"], "Progressing")
        self.assertNotIn("Progressing", health["demo"]["why"])
        self.assertIn("Progressing", health["learning"])
        degraded = probe(False, False)
        degraded["status"]["health"]["status"] = "Degraded"
        self.assertNotIn("Degraded", server.next_check(run, degraded)["demo"]["why"])
        self.assertIn("Degraded", server.next_check(run, degraded)["learning"])
        run["passed"].add("health")
        ready_pod = server.next_check(run, unhealthy)
        self.assertEqual(ready_pod["id"], "ready-pod")
        self.assertEqual(ready_pod["target"], "app.tree")
        self.assertEqual(ready_pod["demonstration_answer"], "1")
        self.assertNotIn("Healthy", ready_pod["demo"]["look"])
        self.assertIn("One Pod is Healthy", ready_pod["learning"])
        run["passed"].add("ready-pod")
        revision = server.next_check(run, unhealthy)
        self.assertEqual(revision["id"], "revision")
        self.assertEqual(revision["demonstration_answer"], "baseline456")
        self.assertIn("previous distinct Revision", revision["demo"]["what"])
        self.assertIn("Deployed At", revision["demo"]["look"])
        self.assertNotIn("abc123", revision["demo"]["look"])
        self.assertIn("abc123", revision["learning"])
        run["passed"].add("revision")
        run["note"] = {"resource": run["application"], "evidence": "Progressing health; older Pod Healthy; new Pod unready; abc123 synced; baseline456 still serving",
                       "revision": "baseline456", "cause": "The new rollout is failing its readiness probe",
                       "fix": "No repair requested"}
        feedback = server.score(run, unhealthy)
        self.assertEqual(feedback["message"], "Release evidence verified")
        self.assertFalse(feedback["fixed"])
        self.assertEqual(feedback["breakdown"]["diagnosis"], 20)
        self.assertEqual(feedback["deployed_revision"], "baseline456")
        self.assertEqual([step["action"] for step in feedback["debrief_steps"]], [
            "We found shop-web-prod in Applications.",
            "We read the Application header.",
            "We compared the Pods in Tree.",
            "We compared revisions in History and Rollback.",
        ])
        self.assertEqual(feedback["debrief_steps"][1]["finding"], "Argo reports Progressing health.")
        self.assertEqual(feedback["debrief_steps"][2]["finding"],
                         "The older Pod is Healthy; Service/django keeps using it while the new Pod is unready.")
        self.assertEqual(feedback["debrief_steps"][3]["finding"],
                         "Argo synced abc123, but that Pod is unready. The older baseline456 release still serves traffic.")

    def test_unhealthy_release_rejects_the_new_unready_revision(self):
        run = session(name="console-unhealthy-version", mode="guided")
        run["serving_revision"] = "baseline456"
        run["passed"] = {"application", "health", "ready-pod"}
        run["visited"].add("app.history")
        unhealthy = probe(False, False)
        unhealthy["status"]["health"]["status"] = "Progressing"
        wrong = server.record_action(run, {"sequence": 1, "type": "evidence_check_answered",
                                           "details": {"check_id": "revision", "answer": "abc123"}}, unhealthy)
        self.assertFalse(wrong["correct"])
        right = server.record_action(run, {"sequence": 2, "type": "evidence_check_answered",
                                           "details": {"check_id": "revision", "answer": "baseline456"}}, unhealthy)
        self.assertTrue(right["correct"])
        self.assertEqual(run["answers"]["revision"], "baseline456")
        self.assertIn("second distinct revision, baselin, is serving", right["message"])

    def test_unhealthy_session_receives_serving_revision_from_controller(self):
        run = session(name="console-unhealthy-version", mode="demonstration")
        run["passed"] = {"application", "health", "ready-pod"}
        unhealthy = probe(False, False)
        unhealthy["status"]["health"]["status"] = "Progressing"
        view = server.session_view(run, run={"id": "run-test", "state": "READY",
                                             "serving_revision": "baseline456"}, probe=unhealthy)
        self.assertEqual(run["serving_revision"], "baseline456")
        self.assertEqual(view["serving_revision"], "baseline456")
        self.assertEqual(view["next_check"]["demonstration_answer"], "baseline456")

    def test_unhealthy_debrief_keeps_the_health_status_the_learner_observed(self):
        run = session(name="console-unhealthy-version", mode="guided")
        run["passed"] = {"application"}
        run["visited"].add("app.header")
        progressing = probe(False, False)
        progressing["status"]["health"]["status"] = "Progressing"
        result = server.record_action(run, {"sequence": 1, "type": "evidence_check_answered",
                                            "details": {"check_id": "health", "answer": "Progressing"}}, progressing)
        self.assertTrue(result["correct"])
        degraded = probe(False, False)
        degraded["status"]["health"]["status"] = "Degraded"
        steps = server.score(run, degraded)["debrief_steps"]
        self.assertEqual(steps[-1]["finding"], "Argo reports Progressing health.")

    def test_answer_confirmation_explains_what_the_evidence_means(self):
        run = session(mode="guided")
        server.record_action(run, {"sequence": 1, "type": "target_visited",
                                   "details": {"target": "apps.list"}}, probe(False, False))
        result = server.record_action(run, {"sequence": 2, "type": "evidence_check_answered",
                                            "details": {"check_id": "application", "answer": "shop-web-prod"}},
                                      probe(False, False))
        self.assertTrue(result["correct"])
        self.assertIn("affected Application", result["message"])

    def test_deployed_revision_step_explains_why_history_matters(self):
        run = session(mode="demonstration")
        run["passed"] = {check["id"] for check in run["pack"]["checks"]}
        view = server.build_session_view(run, {"state": "FIXED"}, probe(), False)
        self.assertEqual(view["next_check"]["id"], "verify-revision")
        self.assertIn("exact commit", view["next_check"]["reason"])
        self.assertIn("History and Rollback", view["next_check"]["demo"]["what"])
        self.assertEqual(view["next_check"]["demonstration_answer"], "abc123")

    def test_repository_failure_includes_working_connection_comparison(self):
        run = session(name="repo-auth", mode="demonstration")
        run["passed"] = {"application", "source"}
        view = server.build_session_view(run, {"state": "READY"}, probe(False, False), False)
        self.assertEqual(view["next_check"]["target"], "settings.repos")
        self.assertIn("known-good", view["next_check"]["reason"])
        self.assertEqual(view["next_check"]["demonstration_answer"], "HTTP")

    def test_guided_check_requires_visit_and_reading(self):
        run = session(mode="guided")
        with self.assertRaisesRegex(ValueError, "visit the target"):
            server.record_action(run, {"sequence": 1, "type": "evidence_check_answered",
                                       "details": {"check_id": "application", "answer": "shop-web-prod"}}, probe())
        server.record_action(run, {"sequence": 1, "type": "target_visited",
                                   "details": {"target": "apps.list"}}, probe())
        wrong = server.record_action(run, {"sequence": 2, "type": "evidence_check_answered",
                                           "details": {"check_id": "application", "answer": "shop-web-staging"}}, probe())
        self.assertFalse(wrong["correct"])
        self.assertEqual(run["passed"], set())
        right = server.record_action(run, {"sequence": 3, "type": "evidence_check_answered",
                                           "details": {"check_id": "application", "answer": "shop-web-prod"}}, probe())
        self.assertTrue(right["correct"])
        self.assertIn("application", run["passed"])

    def test_fixed_challenge_scores_100_with_console_evidence(self):
        run = session()
        run["visited"] = {"apps.list", "resource.events"}
        run["note"] = {"resource": "Deployment/django", "cause": "The deployment references a ConfigMap that does not exist",
                       "revision": "abc123", "evidence": "django-app-missing-config", "fix": "Restored reference"}
        self.assertEqual(server.score(run, probe())["total"], 100)

    def test_debrief_lists_only_completed_checks_in_curriculum_order(self):
        run = session(name="console-orientation", mode="guided")
        run["passed"] = {"revision", "application"}
        steps = server.score(run, probe())["debrief_steps"]
        self.assertEqual([step["action"] for step in steps], [
            "We found shop-web-prod in Applications.",
            "We opened History and Rollback.",
        ])
        self.assertEqual(steps[1]["finding"], "Argo deployed revision abc123.")

    def test_incident_debrief_places_repair_before_revision_verification(self):
        run = session(name="missing-configmap", mode="demonstration")
        run["passed"] = {"application", "missing-name", "verify-revision"}
        steps = server.score(run, probe())["debrief_steps"]
        self.assertEqual([step["action"] for step in steps], [
            "We found shop-web-prod in Applications.",
            "We opened the failing Pod's Events.",
            "We corrected the ConfigMap reference in Git.",
            "We checked History and Rollback after the fix.",
        ])
        self.assertEqual(steps[-1]["finding"], "Argo deployed revision abc123.")

    def test_challenge_debrief_uses_visited_targets_in_visit_order(self):
        run = session(name="repo-auth", mode="challenge")
        run["visited"] = {"apps.list", "settings.repos"}
        run["actions"] = [
            {"type": "target_visited", "details": {"target": "settings.repos"}},
            {"type": "target_visited", "details": {"target": "apps.list"}},
        ]
        steps = server.score(run, probe(False, False))["debrief_steps"]
        self.assertEqual([step["action"] for step in steps], [
            "We opened Settings → Repositories.",
            "We found shop-web-prod in Applications.",
        ])
        self.assertEqual(steps[0]["finding"], "The connected Gitea entry used HTTP.")

    def test_challenge_without_console_visits_summarizes_its_note(self):
        run = session(mode="challenge")
        run["note"] = {"cause": "A missing ConfigMap"}
        self.assertEqual(server.score(run, probe(False, False))["debrief_steps"], [
            {"action": "We submitted an incident note.",
             "finding": "The note recorded the cause as “A missing ConfigMap”."},
        ])

    def test_every_mission_debrief_expands_its_findings(self):
        for name, pack in server.PACKS.items():
            run = session(name=name, mode="demonstration")
            run["passed"] = {check["id"] for check in pack["checks"]}
            if pack["level"] != 1:
                run["passed"].add("verify-revision")
            steps = server.score(run, probe())["debrief_steps"]
            self.assertEqual(len(steps), len(pack["checks"]) + 2 * (pack["level"] != 1), name)
            self.assertNotIn("${", json.dumps(steps), name)

    def test_unfixed_run_is_capped_at_50(self):
        run = session()
        run["visited"] = {"apps.list", "resource.events"}
        run["note"] = {"resource": "Deployment/django", "cause": "The deployment references a ConfigMap that does not exist",
                       "revision": "abc123", "evidence": "django-app-missing-config"}
        self.assertLessEqual(server.score(run, probe(False, False))["total"], 50)

    def test_terminal_only_earns_half_console_evidence(self):
        run = session()
        run["note"] = {"resource": "Deployment/django", "cause": "The deployment references a ConfigMap that does not exist",
                       "revision": "abc123", "evidence": "django-app-missing-config"}
        run["actions"] = [{"type": "terminal_command", "details": {"verb": "kubectl"}}]
        self.assertEqual(server.score(run, probe())["breakdown"]["console_evidence"], 12)

    def test_plaintext_secret_commit_zeroes_practice(self):
        run = session()
        run["actions"] = [{"type": "commit_pushed", "details": {"files": ["chart/django-app/secrets.yaml"]}}]
        feedback = server.score(run, probe())
        self.assertTrue(feedback["leaked_secret"])
        self.assertEqual(feedback["breakdown"]["operational_practice"], 0)

    def test_guided_dead_end_feedback(self):
        run = session(mode="guided")
        running = probe()
        running["operation_running"] = True
        wrong = server.record_action(run, {"sequence": 1, "type": "sync_requested",
                                           "details": {"application": "shop-web-staging"}}, running)
        self.assertEqual(wrong["reason_code"], "wrong_app")
        busy = server.record_action(run, {"sequence": 2, "type": "sync_requested",
                                          "details": {"application": "shop-web-prod"}}, running)
        self.assertEqual(busy["reason_code"], "sync_while_running")
        self.assertTrue(run["actions"][1]["details"]["operation_running"])
        refused = server.record_action(run, {"sequence": 3, "type": "sync_requested",
                                             "details": {"application": "shop-web-prod", "accepted": False}}, running)
        self.assertEqual(refused["reason_code"], "sync_while_running")

    def test_an_accepted_sync_is_not_blamed_for_the_operation_it_started(self):
        # Argo CD refuses a sync while another operation runs, so the running
        # operation the probe sees after an accepted sync is that sync's own.
        run = session(mode="challenge")
        running = probe()
        running["operation_running"] = True
        result = server.record_action(run, {"sequence": 1, "type": "sync_requested",
                                            "details": {"application": "shop-web-prod", "accepted": True}}, running)
        self.assertNotIn("reason_code", result)
        self.assertNotIn("operation_running", run["actions"][0]["details"])
        run["actions"].insert(0, {"type": "diff_viewed", "details": {"application": "shop-web-prod"}})
        self.assertEqual(server.score(run, probe())["breakdown"]["operational_practice"], 10)

    def test_unsafe_prune_and_live_workload_delete_reduce_practice(self):
        run = session(name="orphaned-resource")
        run["actions"] = [
            {"type": "sync_requested", "details": {"application": "shop-web-prod", "prune": True, "resources": []}},
            {"type": "resource_deleted", "details": {"application": "shop-web-prod", "name": "django"}},
        ]
        scored = server.score(run, probe())
        self.assertLessEqual(scored["breakdown"]["operational_practice"], 2)

    def test_check_in_is_recorded_without_changing_progress(self):
        run = session(mode="guided")
        result = server.record_action(run, {"sequence": 1, "type": "check_in_answered",
                                            "details": {"step": "check:application", "choice": "continue",
                                                        "active_seconds": 45}}, probe())
        self.assertTrue(result["accepted"])
        self.assertEqual(run["passed"], set())
        self.assertEqual(run["actions"][0]["type"], "check_in_answered")

    def test_short_sha_answers_match_the_full_revision(self):
        full = "a4e3c92" + "6" * 33
        self.assertTrue(server.answer_matches("a4e3c92", full))
        self.assertFalse(server.answer_matches("a4e3c9", full))

    def test_challenge_scores_the_triggering_revision(self):
        run = session()
        run["trigger_revision"] = "bad1234" + "a" * 33
        run["note"] = {"resource": "Deployment/django", "cause": "The deployment references a ConfigMap that does not exist",
                       "revision": "bad1234", "evidence": "django-app-missing-config"}
        scored = server.score(run, probe())
        self.assertEqual(scored["breakdown"]["diagnosis"], 20)
        run["note"]["revision"] = "abc123"
        self.assertLess(server.score(run, probe())["breakdown"]["diagnosis"], 20)

    def test_plaintext_secret_interrupt_is_visible_in_every_mode(self):
        run = session(mode="challenge")
        run["actions"].append({"type": "commit_pushed", "details": {"files": ["chart/django-app/secrets.yaml"]}})
        view = server.build_session_view(run, {"state": "READY"}, probe(), False)
        self.assertEqual(view["alert"]["reason_code"], "secret_leaked")

    def test_live_edit_reversion_points_back_to_git(self):
        run = session(mode="guided")
        run["actions"].append({"type": "resource_updated", "details": {"application": "shop-web-prod"}})
        server.build_session_view(run, {"state": "READY"}, probe(True, False), False)
        view = server.build_session_view(run, {"state": "READY"}, probe(False, False), False)
        self.assertEqual(view["alert"]["reason_code"], "live_edit_reverted")

    def test_signed_main_push_refreshes_shop_applications(self):
        payload = {"ref": "refs/heads/main", "after": "abc123", "commits": []}
        raw = json.dumps(payload).encode()
        handler = object.__new__(server.Handler)
        handler.raw_body = raw
        handler.headers = {"X-Gitea-Signature": hmac.new(b"test-secret", raw, hashlib.sha256).hexdigest()}
        replies = []
        handler.respond = lambda status, body: replies.append((status, body))
        with patch.object(server, "WEBHOOK_SECRET", "test-secret"), \
             patch.object(server, "controller", return_value=(202, {"refreshed": ["shop-web-prod", "shop-web-staging"]})) as refresh:
            handler.webhook(payload)
        refresh.assert_called_once_with("/api/refresh", "POST", {})
        self.assertEqual(replies[0][0], 202)

    def test_only_pushes_after_preparation_count_as_learner_commits(self):
        trigger = "f" * 40
        pushes = [("RESETTING", "a" * 40), ("INJECTING", trigger), ("READY", trigger),
                  ("INVESTIGATING", "b" * 40)]
        active = session(name="sops-global-mac-mismatch", mode="demonstration")
        with patch.object(server, "WEBHOOK_SECRET", "test-secret"), \
             patch.dict(server.SESSIONS, {"test": active}, clear=True), \
             patch.object(server, "ACTIVE_SESSION_ID", "test"):
            for state, sha in pushes:
                payload = {"ref": "refs/heads/main", "after": sha,
                           "commits": [{"modified": ["chart/django-app/secrets.yaml.enc"], "message": "change"}]}
                raw = json.dumps(payload).encode()
                handler = object.__new__(server.Handler)
                handler.raw_body = raw
                handler.headers = {"X-Gitea-Signature": hmac.new(b"test-secret", raw, hashlib.sha256).hexdigest()}
                handler.respond = lambda status, body: None
                run = {"state": state, "trigger_revision": trigger}
                with patch.object(server, "controller",
                                  side_effect=lambda path, *rest, run=run: (200, run) if path.startswith("/api/runs/") else (202, {})):
                    handler.webhook(payload)
        self.assertEqual([action["details"]["sha"] for action in active["actions"]], ["b" * 40])

    def test_injected_fault_does_not_raise_a_repair_alert(self):
        broken = probe(fixed=False, durable=False)
        broken["status"]["conditions"] = [{"type": "ComparisonError", "message": "Cannot decrypt MAC"}]
        broken["status"]["reconciledAt"] = "2026-11-10T16:06:20Z"
        run = session(name="sops-global-mac-mismatch", mode="demonstration")
        view = server.build_session_view(run, {"state": "READY"}, broken, False)
        self.assertNotIn("alert", view)

    def test_render_error_alert_waits_for_argo_to_compare_the_pushed_commit(self):
        pushes = {
            "Argo comparison noted at push": {"at": server.argo_time("2026-11-10T16:06:30Z"),
                                              "reconciled_before": "2026-11-10T16:06:20Z"},
            "no comparison noted": {"at": server.argo_time("2026-11-10T16:06:30Z"), "reconciled_before": None},
        }
        for name, push in pushes.items():
            with self.subTest(name):
                broken = probe(fixed=False, durable=False)
                broken["status"]["conditions"] = [{"type": "ComparisonError", "message": "MAC mismatch"}]
                broken["status"]["reconciledAt"] = "2026-11-10T16:06:20Z"
                run = session(name="hmac-mismatch", mode="demonstration")
                run["actions"].append({"type": "commit_pushed", **push,
                                       "details": {"sha": "b" * 40, "files": server.PACKS["hmac-mismatch"]["fix_paths"]}})
                # Argo still shows the error it found in the previous commit.
                view = server.build_session_view(run, {"state": "INVESTIGATING"}, broken, False)
                self.assertNotIn("alert", view)
                # A comparison that started before the push can finish after it.
                broken["status"]["reconciledAt"] = "2026-11-10T16:06:29Z"
                broken["annotations"] = {"argocd.argoproj.io/refresh": "hard"}
                view = server.build_session_view(run, {"state": "INVESTIGATING"}, broken, False)
                self.assertNotIn("alert", view)
                broken["status"]["reconciledAt"] = "2026-11-10T16:06:31Z"
                del broken["annotations"]
                view = server.build_session_view(run, {"state": "INVESTIGATING"}, broken, False)
                self.assertEqual(view["alert"]["reason_code"], "fix_broke_render")

    def test_check_with_two_places_points_where_argo_shows_the_error(self):
        render_failed = probe(fixed=False, durable=False)
        render_failed["status"]["conditions"] = [{"type": "ComparisonError", "message": "cannot render secrets"}]
        apply_failed = probe(fixed=False, durable=False)
        apply_failed["status"]["operationState"] = {"phase": "Failed", "message": "invalid=env-name is not valid"}
        cases = [("render failure", render_failed, set(), "app.conditions"),
                 ("apply failure", apply_failed, set(), "app.operation"),
                 ("already visited", apply_failed, {"app.conditions"}, "app.conditions")]
        for name, status, visited, expected in cases:
            with self.subTest(name):
                run = session(name="wrong-type-sops", mode="demonstration")
                run["passed"] = {"application"}
                run["visited"] = visited
                self.assertEqual(server.next_check(run, status)["target"], expected)

    def test_push_notes_argo_comparison_before_requesting_refresh(self):
        active = session(name="hmac-mismatch", mode="demonstration")
        payload = {"ref": "refs/heads/main", "after": "b" * 40,
                   "commits": [{"modified": ["chart/django-app/values.yaml"], "message": "fix"}]}
        raw = json.dumps(payload).encode()
        handler = object.__new__(server.Handler)
        handler.raw_body = raw
        handler.headers = {"X-Gitea-Signature": hmac.new(b"test-secret", raw, hashlib.sha256).hexdigest()}
        handler.respond = lambda status, body: None
        calls = []

        def controller(path, *rest):
            calls.append(path.split("?")[0])
            if path.startswith("/probe"):
                return 200, {"status": {"reconciledAt": "2026-11-10T16:06:20Z"}}
            if path.startswith("/api/runs/"):
                return 200, {"state": "INVESTIGATING", "trigger_revision": "f" * 40}
            return 202, {}
        with patch.object(server, "WEBHOOK_SECRET", "test-secret"), \
             patch.dict(server.SESSIONS, {"test": active}, clear=True), \
             patch.object(server, "ACTIVE_SESSION_ID", "test"), \
             patch.object(server, "controller", side_effect=controller):
            handler.webhook(payload)
        self.assertLess(calls.index("/probe"), calls.index("/api/refresh"))
        self.assertEqual(active["actions"][0]["reconciled_before"], "2026-11-10T16:06:20Z")

    def test_invalid_webhook_signature_cannot_refresh(self):
        payload = {"ref": "refs/heads/main", "after": "abc123", "commits": []}
        handler = object.__new__(server.Handler)
        handler.raw_body = json.dumps(payload).encode()
        handler.headers = {"X-Gitea-Signature": "bad"}
        replies = []
        handler.respond = lambda status, body: replies.append((status, body))
        with patch.object(server, "WEBHOOK_SECRET", "test-secret"), patch.object(server, "controller") as refresh:
            handler.webhook(payload)
        refresh.assert_not_called()
        self.assertEqual(replies[0][0], 401)

    def test_websocket_stream_requires_session_token(self):
        handler = object.__new__(server.Handler)
        handler.headers = {"Sec-WebSocket-Protocol": "argo-coach, token.wrong"}
        replies = []
        handler.respond = lambda status, body: replies.append((status, body))
        with patch.dict(server.SESSIONS, {"session-test": {"token": "secret"}}, clear=True):
            handler.session_stream("session-test")
        self.assertEqual(replies[0][0], 401)

    def test_websocket_stream_accepts_masked_browser_close(self):
        mask = b"abcd"
        reason = b"\x03\xe8recorder reconnect check"
        encoded = bytes(byte ^ mask[index % 4] for index, byte in enumerate(reason))
        opcode, payload = server.websocket_client_control(io.BytesIO(
            bytes([0x88, 0x80 | len(reason)]) + mask + encoded))
        self.assertEqual((opcode, payload), (8, reason))

    def test_terminal_signal_attaches_only_to_current_session(self):
        active = session()
        stale = session()
        active["id"], stale["id"] = "active", "stale"
        handler = object.__new__(server.Handler)
        handler.path = "/api/events/terminal"
        handler.headers = {"X-Lab-Terminal-Token": "test-token"}
        handler.body = lambda: {"verb": "kubectl", "exit_code": 0}
        replies = []
        handler.respond = lambda status, body: replies.append((status, body))
        with patch.object(server, "TERMINAL_TOKEN", "test-token"), \
             patch.object(server, "ACTIVE_SESSION_ID", "active"), \
             patch.dict(server.SESSIONS, {"active": active, "stale": stale}, clear=True), \
             patch.object(server, "log_event"):
            handler.do_POST()
        self.assertEqual(replies[0][0], 202)
        self.assertEqual(active["actions"][0]["details"], {"verb": "kubectl", "exit_code": 0})
        self.assertEqual(stale["actions"], [])

    def test_exploring_after_the_debrief_does_not_rescore_the_run(self):
        run = session(name="console-orientation", mode="guided")
        run["token"] = "session-token"
        feedback = {"total": None, "fixed": True, "debrief_steps": []}
        run["feedback"] = feedback
        handler = object.__new__(server.Handler)
        handler.path = "/api/sessions/test/actions"
        handler.headers = {"Authorization": "Bearer session-token"}
        handler.body = lambda: {"sequence": 1, "type": "target_visited",
                                "details": {"target": "app.history", "application": "shop-web-prod"}}
        replies = []
        handler.respond = lambda status, body: replies.append((status, body))
        calls = []
        with patch.dict(server.SESSIONS, {"test": run}, clear=True), \
             patch.object(server, "controller", side_effect=lambda *args: calls.append(args) or (200, {"state": "COMPLETED"})), \
             patch.object(server, "session_view", return_value={"feedback": feedback}):
            handler.do_POST()
        self.assertEqual(replies, [(202, {"evaluation": {"accepted": False, "reason_code": "run_complete"},
                                          "session": {"feedback": feedback}})])
        self.assertEqual(run["actions"], [])
        self.assertEqual(run["visited"], set())
        self.assertIs(run["feedback"], feedback)
        self.assertFalse(any("/state" in str(call[0]) for call in calls))

    def test_repair_plan_is_passed_through_for_demonstrations_only(self):
        plan = {"scenario": "missing-configmap", "steps": [{"id": "terminal"}]}
        for mode, expected in (("demonstration", (200, plan)), ("guided", (403, {"error": "demonstration only"})),
                               ("challenge", (403, {"error": "demonstration only"}))):
            run = session(mode=mode)
            run["token"] = "session-token"
            handler = object.__new__(server.Handler)
            handler.path = "/api/sessions/test/repair-plan"
            handler.headers = {"Authorization": "Bearer session-token"}
            replies, calls = [], []
            handler.respond = lambda status, body: replies.append((status, body))
            with patch.dict(server.SESSIONS, {"test": run}, clear=True), \
                 patch.object(server, "controller", side_effect=lambda *args: calls.append(args) or (200, plan)):
                handler.do_GET()
            self.assertEqual(replies, [expected], mode)
            self.assertEqual(calls, [("/api/runs/run-test/repair-plan",)] if mode == "demonstration" else [], mode)

    def test_demonstration_records_which_repair_step_fell_back(self):
        run = session(mode="demonstration")
        server.record_action(run, {"sequence": 1, "type": "demo_fallback",
                                   "details": {"step": "prune", "reason": "Sync did not open"}}, probe(fixed=False))
        self.assertEqual(run["actions"][0]["type"], "demo_fallback")
        self.assertEqual(run["actions"][0]["details"]["step"], "prune")
        with self.assertRaises(ValueError):
            server.record_action(session(mode="guided"), {"sequence": 1, "type": "demo_fallback", "details": {}},
                                 probe(fixed=False))


if __name__ == "__main__":
    unittest.main()
