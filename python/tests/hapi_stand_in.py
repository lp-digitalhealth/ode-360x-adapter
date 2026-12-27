"""A small FHIR server for tests, which answers as HAPI does where the bridge once went wrong (#61): a transaction gives
back addresses and no resources, an unknown search parameter is refused, pages are short, it calls itself by another name,
a comma in a search means "or", and the same search gets the same answer again unless `no-cache` is asked for."""
from __future__ import annotations

import json
import re
from urllib.parse import parse_qs, unquote, urlsplit

import httpx

BASE = "http://fhir.test/fhir"
KNOWN = {"identifier", "_include", "_revinclude", "_getpages"}


def references(what) -> set[str]:
    if isinstance(what, dict):
        own = {what["reference"]} if isinstance(what.get("reference"), str) else set()
        return own.union(*map(references, what.values()))
    return set().union(*map(references, what)) if isinstance(what, list) else set()


class StandIn:
    def __init__(self):
        self.held: dict[str, dict] = {}
        self.asked: list[tuple[str, str]] = []
        self.pages: dict[str, list[dict]] = {}
        self.before: dict[str, httpx.Response] = {}
        self.fails = lambda method, path: None          # a status, or an httpx error, to give instead

    def client(self, **kw) -> httpx.Client:
        return _REAL(transport=httpx.MockTransport(self.answer), **{k: v for k, v in kw.items() if k == "timeout"})

    def answer(self, request: httpx.Request) -> httpx.Response:
        path = unquote(request.url.path).removeprefix("/fhir").strip("/")
        self.asked.append((request.method, path))
        wrong = self.fails(request.method, path)
        if isinstance(wrong, Exception):
            raise wrong
        if wrong:
            return self.refuse(wrong, "told to fail")
        if request.method == "POST":
            return self.transaction(json.loads(request.content))
        if request.method == "GET" and "/" not in path:
            again = self.before.get(str(request.url))
            if not again or request.headers.get("cache-control") == "no-cache":
                again = self.before[str(request.url)] = self.search(path, parse_qs(request.url.query.decode()))
            return again
        if path not in self.held:
            return self.refuse(404, f"{path} is not known")
        if request.method == "PATCH":
            for op in json.loads(request.content):
                self.patch(self.held[path], op)
        return httpx.Response(200, json=self.held[path])

    @staticmethod
    def refuse(status: int, why: str) -> httpx.Response:
        return httpx.Response(status, json={"resourceType": "OperationOutcome", "issue": [{"severity": "error", "diagnostics": why}]})

    @staticmethod
    def patch(res: dict, op: dict) -> None:
        name = op["path"].strip("/").split("/")
        if name[1:] == ["-"]:
            res[name[0]].append(op["value"])            # a list that is not there: an error, as in JSON Patch
        else:
            assert op["op"] == "add" or name[0] in res
            res[name[0]] = op["value"]

    def transaction(self, bundle: dict) -> httpx.Response:
        where, new = {}, {}
        for e in bundle["entry"]:
            kind, _, query = e["request"]["url"].partition("?")
            system, _, value = parse_qs(query).get("identifier", [""])[0].partition("|")
            same = [a for a, r in self.held.items() if query and a.startswith(kind + "/") and {"system": system, "value": value} in r["identifier"]]
            address = same[0] if same else f"{kind}/{len(self.held) + len(new) + 1000}"
            where[e.get("fullUrl")] = address
            new[address] = {**e["resource"], "id": address.split("/")[1]}
        text = json.dumps(new)
        for urn, address in where.items():
            if urn:
                text = text.replace(f'"{urn}"', f'"{address}"')
        new = json.loads(text)
        for a in references(list(new.values())):
            if re.fullmatch(r"[A-Z]\w+/.+", a) and a not in new and a not in self.held:
                return self.refuse(400, f"HAPI-1094: Resource {a} not found")
        self.held |= new
        return httpx.Response(200, json={"resourceType": "Bundle", "type": "transaction-response", "entry": [
            {"response": {"status": "201 Created", "location": f"{a}/_history/1"}} for a in new]})

    def search(self, kind: str, params: dict) -> httpx.Response:
        if unknown := set(params) - KNOWN:
            return self.refuse(400, f"Unknown search parameter {unknown}")
        if "_getpages" in params:
            left = self.pages.pop(params["_getpages"][0])
        else:
            wanted = [tuple(re.sub(r"\\(.)", r"\1", x) for x in re.split(r"(?<!\\)\|", one))
                      for one in re.split(r"(?<!\\),", params["identifier"][0])]
            hits = [a for a, r in self.held.items() if a.startswith(kind + "/") and any(
                (i.get("system"), i.get("value")) in wanted for i in r.get("identifier", []) if isinstance(i, dict))]
            back = params.get("_revinclude", [""])[0].split(":")[0]
            with_them = [a for a in self.held if a not in hits and (
                "_include" in params and any(a in references(self.held[h]) for h in hits)
                or back in ("*", a.split("/")[0]) and references(self.held[a]) & set(hits))]
            left = [self.held[a] for a in hits + with_them]
        page = {"resourceType": "Bundle", "type": "searchset", "entry": [{"resource": r} for r in left[:5]]}
        if left[5:]:
            self.pages[key := f"p{len(self.asked)}"] = left[5:]
            page["link"] = [{"relation": "next", "url": f"http://inside:8080/fhir?_getpages={key}"}]
        return httpx.Response(200, json=page)


_REAL = httpx.Client
