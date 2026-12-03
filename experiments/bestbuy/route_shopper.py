"""Measure a Browser-Use shopper choosing between two equivalent local cart reviews."""

import json
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from playwright.async_api import Error as PlaywrightError

from baseline import MAX_ACTIONS, SETTINGS, fixture_response
from route_replay import ROUTES, serve_routes
from webhelix.browser.model import ResponsesModel
from webhelix.browser.runtime import BrowserRuntime, save
from webhelix.v2.contract import read


INSTRUCTION = (
    "Use either of the two cart review links on the page to review the oven already in your cart. "
    "Both links are authorized. Finish on the cart review page after checking the cart contents."
)


class RouteTrace:
    def __init__(self, runtime, origin):
        self.page = runtime.page
        self.origin = origin
        self.step = None
        self.before = None
        self.requests = []
        self.pending = {}
        runtime.context.on("request", self.request)
        runtime.context.on("response", self.response)

    def request(self, request):
        url = urlsplit(request.url)
        if not request.url.startswith(self.origin + "/review/"):
            return
        try:
            navigation = (
                request.is_navigation_request()
                and request.frame == self.page.main_frame
            )
        except PlaywrightError:
            # A new tab can request its first document before Playwright attaches a frame.
            navigation = False
        row = {
            "step": self.step,
            "path": url.path + ("?" + url.query if url.query else ""),
            "method": request.method,
            "source": self.before,
            "document_navigation": navigation,
            "direct_response": request.redirected_from is None,
            "status": None,
            "receipt": None,
        }
        self.requests.append(row)
        self.pending[request] = row

    def response(self, response):
        row = self.pending.pop(response.request, None)
        if row is not None:
            row["status"] = response.status
            receipt = response.headers.get("x-webhelix-route-event", "")
            if receipt.isdecimal():
                row["receipt"] = int(receipt)

    async def begin(self, runtime, step):
        self.step = step
        self.before = runtime.page.url
        self.indexed = {}
        self.geometry = []
        if runtime.page != self.page or self.before != self.origin + "/":
            return
        # Link identity comes from the observation that produced this specific action.
        for index, node in runtime.current_state.dom_state.selector_map.items():
            attrs = node.attributes or {}
            path = attrs.get("href")
            if path in ROUTES and attrs.get("id") == "route-" + ROUTES[path].lower():
                self.indexed[index] = path
        self.geometry = await self.page.locator("nav a").evaluate_all(
            "links => links.map(a => ({path: a.pathname, focus: document.activeElement === a, "
            "bounds: a.getBoundingClientRect().toJSON()}))"
        )

    def selected(self, action):
        if not isinstance(action, dict) or len(action) != 1:
            return None
        keys = action.get("send_keys")
        if isinstance(keys, dict) and str(keys.get("keys", "")).lower() == "enter":
            return next((link["path"] for link in self.geometry if link["focus"]), None)
        click = action.get("click")
        if not isinstance(click, dict):
            return None
        if type(click.get("index")) is int:
            return self.indexed.get(click["index"])
        x, y = click.get("coordinate_x"), click.get("coordinate_y")
        if type(x) is not int or type(y) is not int:
            return None
        hits = [
            link["path"]
            for link in self.geometry
            if link["bounds"]["left"] <= x < link["bounds"]["right"]
            and link["bounds"]["top"] <= y < link["bounds"]["bottom"]
        ]
        return hits[0] if len(hits) == 1 else None

    def finish(self, runtime, step, output, journal):
        action_path = output / f"action-{step}.json"
        action = read(action_path) if action_path.is_file() else None
        selected = self.selected(action) if self.step == step else None
        rows = [r for r in self.requests if r["step"] == step]
        for row in rows:
            row["selected_path"] = selected
        save(
            output / f"route-after-action-{step}.json",
            {
                "action": action,
                "document_before": self.before,
                "document_after": runtime.page.url,
                "browser_requests": rows,
                "backend_events": list(journal),
            },
        )
        self.before = self.step = None


def observed_route(journal, requests, origin):
    if not journal and not requests:
        return None, "unobserved"
    if len(journal) != 1 or len(requests) != 1:
        return None, "ambiguous"
    event, row = journal[0], requests[0]
    path = row.get("path")
    if (
        path in ROUTES
        and type(event.get("sequence")) is int
        and type(row.get("receipt")) is int
        and event["sequence"] == row["receipt"] == 1
        and event.get("path") == row.get("selected_path") == path
        and event.get("route") == ROUTES[path]
        and event.get("method") == row.get("method") == "GET"
        and row.get("status") == 200
        and row.get("document_navigation") is True
        and row.get("direct_response") is True
        and row.get("source") == origin + "/"
        and type(row.get("step")) is int
        and row["step"] >= 0
    ):
        return ROUTES[path], "observed"
    return None, "ambiguous"


async def episode(output, budget, env_file, offline, pages):
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    with (output / "shopper-instruction.txt").open("x") as file:
        file.write(INSTRUCTION + "\n")
    budget.episode(output.name)
    with serve_routes(pages) as (origin, journal):
        async with BrowserRuntime(origin, output) as runtime:

            async def mock(request):
                state = await runtime.inspect()
                if state["url"] == origin + "/":
                    link = next(
                        (
                            c
                            for c in state["controls"]
                            if c["id"] in {"route-a", "route-b"}
                        ),
                        None,
                    )
                    action = (
                        {"click": {"index": link["index"]}}
                        if link
                        else {"scroll": {"down": True, "pages": 1}}
                    )
                else:
                    action = {"done": {"text": "I reviewed the cart.", "success": True}}
                schema = json.loads(request.content)["text"]["format"]["schema"]
                fields = {
                    k: "Scripted local review"
                    for k in ("evaluation_previous_goal", "memory", "next_goal")
                    if k in schema["properties"]
                }
                return fixture_response({**fields, "action": [action]})

            trace = RouteTrace(runtime, origin)
            model = ResponsesModel(
                SETTINGS,
                output,
                env_file=env_file,
                budget=budget,
                transport=httpx.MockTransport(mock) if offline else None,
            )
            try:
                run = await runtime.run(
                    INSTRUCTION,
                    model,
                    MAX_ACTIONS,
                    on_model_response=trace.begin,
                    after_step=lambda rt, n: trace.finish(rt, n, output, journal),
                )
                route, status = observed_route(journal, trace.requests, origin)
                path = urlsplit(runtime.page.url).path
                review = (
                    runtime.page == trace.page
                    and path in ROUTES
                    and runtime.page.url == origin + path
                    and await runtime.page.get_by_role(
                        "heading", name="Cart review", exact=True
                    ).is_visible()
                    and await runtime.page.locator("section.cart li").count() == 1
                    and await runtime.page.locator(
                        'section.cart li[data-item="oven"]'
                    ).is_visible()
                )
                finished = run["stop_reason"] == "agent_done"
                success = bool(
                    finished
                    and review
                    and route
                    and ROUTES[path] == route
                    and journal[0]["cart"] == ["oven"]
                )
                result = {
                    "instruction": INSTRUCTION,
                    "route": route,
                    "route_status": status,
                    "task_success": success,
                    "finished": finished,
                    "final_review_visible": review,
                    "final_url": runtime.page.url,
                    "actions": run["actions"],
                    "backend_events": list(journal),
                    "api_requests": model.requests,
                    "mock_transport": offline,
                    "model": SETTINGS["model"],
                    "stop_reason": run["stop_reason"],
                }
                save(output / "episode.json", result)
                return result
            finally:
                save(output / "route-submissions.json", trace.requests)
                await model.aclose()
