"""
The local JSON API, served for real on a random port over a BotService with fake exchanges.
"""

import http.client
import json
import os
import stat
import threading

import pytest

from engine.api import ApiServer, read_token, resolve_token, token_path
from engine.models import Position
from tests.helpers import FakeExchange, make_service, spec

TOKEN = "test-token"


class Client:
    def __init__(self, port):
        self.port = port

    def request(self, method, path, body=None, token=TOKEN, raw=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        data = raw if raw is not None else (json.dumps(body) if body is not None else None)
        if data is not None:
            headers["Content-Type"] = "application/json"
        conn.request(method, path, body=data, headers=headers)
        response = conn.getresponse()
        result = response.status, json.loads(response.read())
        conn.close()
        return result


def serve(service):
    server = ApiServer(service, TOKEN, "127.0.0.1", 0)
    # A short poll interval keeps shutdown() quick in tests (the default waits up to 0.5 s)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    return server


@pytest.fixture
def setup():
    service, exchanges = make_service()
    server = serve(service)
    yield Client(server.server_address[1]), service, exchanges
    server.shutdown()
    server.server_close()


@pytest.fixture
def api(setup):
    return setup[0]


def error_code(response):
    return response[0], response[1]["error"]["code"]


class TestAuth:
    def test_health_needs_no_token(self, api):
        assert api.request("GET", "/v1/health", token=None) == (200, {"status": "ok"})

    @pytest.mark.parametrize("token", [None, "wrong"])
    def test_everything_else_does(self, api, token):
        assert error_code(api.request("GET", "/v1/strategies", token=token)) == (401, "unauthorized")

    def test_unknown_paths_are_401_without_a_token(self, api):
        assert error_code(api.request("GET", "/v1/secret", token=None)) == (401, "unauthorized")

    def test_token_is_required_to_build_a_server(self):
        service, _ = make_service()
        with pytest.raises(ValueError):
            ApiServer(service, "", "127.0.0.1", 0)


class TestToken:
    def test_created_once_owner_only_and_reused(self, isolated_config):
        token, source = resolve_token()

        path = isolated_config / "tradingbot" / "api-token"
        assert (token_path(), source) == (path, f"{path} (new)")
        assert len(token) >= 40 and path.read_text().strip() == token
        if os.name == "posix":
            assert stat.S_IMODE(path.stat().st_mode) == 0o600
            assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700

        assert resolve_token() == (token, str(path))  # Same token after a restart
        assert read_token() == token  # What a client sends

    def test_environment_variable_wins(self, monkeypatch, isolated_config):
        monkeypatch.setenv("TRADINGBOT_API_TOKEN", "from-env")

        assert resolve_token() == ("from-env", "TRADINGBOT_API_TOKEN")
        assert read_token() == "from-env"
        assert not (isolated_config / "tradingbot").exists()

    def test_client_without_daemon_has_no_token(self):
        assert read_token() is None

    def test_empty_file_gets_a_new_token(self, isolated_config):
        path = token_path()
        path.parent.mkdir(parents=True)
        path.write_text("\n")
        path.chmod(0o600)

        token, source = resolve_token()

        assert token and source.endswith("(new)")

    @pytest.mark.skipif(os.name != "posix", reason="POSIX permissions")
    def test_warns_when_others_can_read_the_file(self, caplog):
        path = token_path()
        path.parent.mkdir(parents=True)
        path.write_text("abc")
        path.chmod(0o644)

        assert resolve_token()[0] == "abc"
        assert "can be read by other users" in caplog.text


class TestStrategies:
    def test_strategy_types(self, api):
        status, body = api.request("GET", "/v1/strategy-types")

        assert status == 200
        assert body["exchanges"] == ["Fake"]
        assert "1m" in body["timeframes"]
        assert {"name": "Breakout", "params": {"min_volume": "float"}} in body["strategy_types"]

    def test_start_list_get_stop(self, api):
        status, started = api.request("POST", "/v1/strategies", spec())
        assert (status, started["id"], started["status"]) == (201, 1, "running")

        assert api.request("GET", "/v1/strategies")[1]["strategies"] == [started]
        assert api.request("GET", "/v1/strategies/1") == (200, started)

        status, stopped = api.request("DELETE", "/v1/strategies/1")
        assert (status, stopped["status"]) == (200, "stopped")

    def test_stop_with_close_position(self, setup):
        api, _, exchanges = setup
        api.request("POST", "/v1/strategies", spec())
        exchanges["Fake"].clients[0].strategies[1]._open_position(1)

        status, stopped = api.request("DELETE", "/v1/strategies/1?close_position=true")

        assert status == 200
        assert [t["status"] for t in stopped["closed_trades"]] == ["closed"]

    def test_bad_flag(self, api):
        api.request("POST", "/v1/strategies", spec())

        assert error_code(api.request("DELETE", "/v1/strategies/1?close_position=maybe")) == (400, "invalid_request")

    def test_invalid_spec(self, api):
        status, body = api.request("POST", "/v1/strategies", spec(timeframe="2m"))

        assert (status, body["error"]) == (400, {"code": "invalid_request", "message": "Unsupported timeframe '2m'"})

    def test_over_a_limit_is_403(self, api):
        status, body = api.request("POST", "/v1/strategies", spec(balance_pct=50))

        assert (status, body["error"]["code"]) == (403, "guardrail")
        assert "over the limit of 10 %" in body["error"]["message"]

    def test_bad_parameter_value_is_400_not_500(self, api):
        status, body = api.request("POST", "/v1/strategies", spec(params={"min_volume": "lots"}))

        assert (status, body["error"]) == (400, {"code": "invalid_request",
                                                 "message": "min_volume must be a float, not 'lots'"})

    @pytest.mark.parametrize("value, message", [(-1, "stop_loss must be above 0, not -1"),
                                                (float("nan"), "stop_loss must be a finite number, not nan")])
    def test_bad_stop_loss_starts_nothing(self, api, value, message):
        # Python's json writes and reads nan as NaN, so it can arrive in a request body
        status, body = api.request("POST", "/v1/strategies", spec(stop_loss=value))

        assert (status, body["error"]) == (400, {"code": "invalid_request", "message": message})
        assert api.request("GET", "/v1/strategies") == (200, {"strategies": []})

    @pytest.mark.parametrize("raw", ["[1, 2]", "{not json", ""])
    def test_body_must_be_a_json_object(self, api, raw):
        assert error_code(api.request("POST", "/v1/strategies", raw=raw)) == (400, "invalid_request")

    @pytest.mark.parametrize("method, path", [("GET", "/v1/strategies/9"), ("DELETE", "/v1/strategies/9"),
                                              ("GET", "/v1/nothing")])
    def test_not_found(self, api, method, path):
        assert error_code(api.request(method, path)) == (404, "not_found")

    def test_method_not_allowed(self, api):
        assert error_code(api.request("PUT", "/v1/strategies", spec())) == (405, "method_not_allowed")


class TestPositionsAndTrades:
    def test_list_and_close(self, setup):
        api, _, exchanges = setup
        api.request("POST", "/v1/strategies", spec())
        client = exchanges["Fake"].clients[0]
        client.positions = [Position({"symbol": "BTCUSDT", "side": "long", "qty": "0.5", "avg_entry_price": "100",
                                      "current_price": "101", "unrealized_pl": "0.5"}, "alpaca")]

        status, body = api.request("GET", "/v1/positions?exchange=Fake")
        assert (status, [p["symbol"] for p in body["positions"]]) == (200, ["BTCUSDT"])

        status, closed = api.request("POST", "/v1/positions/close", {"exchange": "Fake", "symbol": "BTCUSDT"})
        assert (status, closed["order_status"]) == (200, "filled")

        assert error_code(api.request("POST", "/v1/positions/close", {"exchange": "Fake", "symbol": "BTCUSDT"})) == \
            (404, "not_found")

    def test_close_needs_exchange_and_symbol(self, api):
        assert error_code(api.request("POST", "/v1/positions/close", {"exchange": "Fake"})) == (400, "invalid_request")

    def test_trades(self, setup):
        api, _, exchanges = setup
        api.request("POST", "/v1/strategies", spec())
        exchanges["Fake"].clients[0].strategies[1]._open_position(1)

        status, body = api.request("GET", "/v1/trades?strategy_id=1")

        assert (status, [t["side"] for t in body["trades"]]) == (200, ["long"])
        assert error_code(api.request("GET", "/v1/trades?strategy_id=x")) == (400, "invalid_request")


class TestServiceErrors:
    def test_missing_credentials_is_503(self):
        service, _ = make_service(Fake=FakeExchange(credentials=None))
        server = serve(service)
        try:
            api = Client(server.server_address[1])
            assert error_code(api.request("POST", "/v1/strategies", spec())) == (503, "credentials_missing")
        finally:
            server.shutdown()
            server.server_close()

    def test_exchange_problem_is_502(self):
        service, _ = make_service(Fake=FakeExchange(contracts={}))
        server = serve(service)
        try:
            api = Client(server.server_address[1])
            assert error_code(api.request("POST", "/v1/strategies", spec())) == (502, "exchange_error")
        finally:
            server.shutdown()
            server.server_close()

    def test_unexpected_error_is_500_without_details(self, setup, caplog):
        api, service, _ = setup
        service.list_strategies = lambda: 1 / 0

        status, body = api.request("GET", "/v1/strategies")

        assert (status, body["error"]) == (500, {"code": "internal_error", "message": "Internal error, see the log"})
        assert "ZeroDivisionError" in caplog.text
