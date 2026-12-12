"""In-memory T3 peer for the provisional advisory protocol."""

from __future__ import annotations

from collections import defaultdict
from copy import deepcopy


class Clock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class ScriptedPeer:
    mode_limit = "approval-required"

    def __init__(self):
        self.calls = []
        self.hooks = defaultdict(dict)
        self.visits = defaultdict(int)
        self.project = {
            "id": "review-project", "targetId": "synthetic-host", "workspaceRoot": "/synthetic/review",
            "scripts": [], "trackedFolders": [], "empty": True,
        }
        self.capabilities = {
            "targetId": "synthetic-host", "runtimeMode": "approval-required", "providers": [{
                "providerInstanceId": "review-instance", "driverKind": "codex",
                "authentication": "codex_subscription", "canRunChildTask": True,
                "models": [{"id": "synthetic-model"}], "runtimeModes": ["approval-required"],
            }],
        }
        self.room = {None: {"threads": [], "nextCursor": None}}
        self.thread = None
        self.launch_request = None
        self.reply = "Evidence from the supplied document.\n\nAGREE\n"
        self.page_units = 13_000
        self.first_page_items = None

    def at(self, event, hook, *, visit=1):
        self.hooks[event][visit] = hook

    def arguments(self, method):
        return [args for name, args, _ in self.calls if name == method]

    def call(self, method, params, timeout):
        assert timeout > 0
        self.calls.append((method, deepcopy(params), timeout))
        event, result = self._dispatch(method, params)
        self.visits[event] += 1
        result = deepcopy(result)
        hook = self.hooks[event].get(self.visits[event])
        if hook:
            hook(result)
        return result

    def _dispatch(self, method, params):
        if method == "orchestrator_capabilities":
            return "provider", self.capabilities
        if method == "t3_project_read":
            return "project", self.project
        if method == "t3_thread_list":
            return "room", self.room[params.get("cursor")]
        if method == "t3_thread_launch":
            if self.thread is None:
                self.launch_request = deepcopy(params)
                self.thread = {
                    "id": "synthetic-thread", "projectId": params["projectId"], "targetId": "synthetic-host",
                    "title": params["title"], "runtimeMode": params["runtimeMode"],
                    "providerInstanceId": params["modelSelection"]["instanceId"],
                    "model": params["modelSelection"]["model"], "workspaceRoot": self.project["workspaceRoot"],
                    "worktreePath": None, "branch": None, "activeRunId": None, "latestRunId": None,
                    "status": "idle", "queuedRuns": [], "pendingBackgroundTasks": [], "pendingRequests": [],
                    "reviewQualification": {
                        "sandboxPolicy": {"type": "readOnly", "networkAccess": False},
                        "credentialAccess": False, "externalTools": False, "escalation": False,
                    },
                }
            else:
                assert params == self.launch_request
            return "launch", {"threadId": self.thread["id"]}
        assert self.thread is not None and params["threadId"] == "synthetic-thread"
        if method == "t3_thread_send":
            assert self.thread["latestRunId"] is None
            self.thread.update(activeRunId="synthetic-run", latestRunId="synthetic-run", status="running")
            return "send", {"runId": "synthetic-run"}
        if method == "t3_thread_wait":
            if self.thread["status"] == "running" and not self.thread["pendingRequests"]:
                self.thread.update(activeRunId=None, status="completed")
            return "wait", {
                "status": self.thread["status"], "timedOut": False,
                "pendingRequests": self.thread["pendingRequests"],
            }
        if method == "t3_thread_interrupt":
            assert params["stop"] is True
            self.thread.update(activeRunId=None, queuedRuns=[], pendingBackgroundTasks=[], pendingRequests=[],
                               status="interrupted" if self.thread["latestRunId"] else "idle")
            return "interrupt", {}
        if method == "t3_thread_read":
            params_for_page = "maxCharsPerItem" in params
            response = {"thread": self.thread, "items": [], "earlierPosition": None}
            if not params_for_page:
                return "detail", response
            if self.first_page_items is not None and "beforePosition" not in params and "itemId" not in params:
                response.update(items=self.first_page_items, earlierPosition=10)
                return "timeline", response
            response["items"] = [self._reply_item(params)]
            return "page" if "itemId" in params else "timeline", response
        raise AssertionError(f"unexpected tool {method}")

    def _reply_item(self, params):
        offset = params.get("textOffset", 0)
        units = 0
        text = []
        for char in self.reply:
            if units >= offset:
                size = 2 if ord(char) > 0xffff else 1
                if units + size > offset + self.page_units:
                    break
                text.append(char)
            units += 2 if ord(char) > 0xffff else 1
        expected = len(self.reply.encode("utf-16-le")) // 2
        return {"runId": "synthetic-run", "type": "assistant_message", "itemId": "synthetic-final",
                "text": "".join(text), "textTruncated": units < expected,
                "nextTextOffset": units if units < expected else None}
