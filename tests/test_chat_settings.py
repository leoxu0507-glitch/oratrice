from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from oratrice_api import create_api
from oratrice_api.conversation import ChatSettings


class RecordingFacade:
    def __init__(self):
        self.calls = []

    def chat(self, **values):
        self.calls.append(values)
        return {'content': 'ok', 'finish_reason': 'stop'}

    def stream(self, **values):
        self.calls.append(values)
        yield SimpleNamespace(content='ok', finish_reason='stop')


def test_default_config_and_legacy_requests():
    facade = RecordingFacade()
    with TestClient(create_api(application=SimpleNamespace(facade=facade))) as client:
        response = client.get('/chat/config')
        assert response.headers['cache-control'] == 'no-store'
        assert response.json() == {'max_history_messages': 12, 'max_context_bytes': 1536,
                                   'message_overhead_bytes': 32, 'max_reply_tokens': 256,
                                   'request_timeout_ms': 120000}
        assert client.post('/chat', json={'message': 'hello', 'max_tokens': 900}).status_code == 200
        assert facade.calls[-1]['max_tokens'] == 900
        assert client.post('/chat', json={'message': 'hello', 'history': [], 'max_tokens': 900}).status_code == 422


def test_profile_settings_apply_to_both_routes_and_safe_config(monkeypatch):
    facade = RecordingFacade()
    settings = {'max_context_bytes': 4096, 'max_reply_tokens': 3072, 'request_timeout_seconds': 600}
    app = SimpleNamespace(facade=facade, configuration=SimpleNamespace(defaults={'chat': settings, 'secret': 'private'}))
    from oratrice_api import app as api_module
    real_session = api_module.StreamSession
    deadlines = []
    def session(*args, **kwargs):
        deadlines.append(kwargs['delivery_seconds'])
        return real_session(*args, **kwargs)
    monkeypatch.setattr(api_module, 'StreamSession', session)
    with TestClient(create_api(application=app)) as client:
        config = client.get('/chat/config').json()
        assert config == {'max_history_messages': 12, 'max_context_bytes': 4096,
                          'message_overhead_bytes': 32, 'max_reply_tokens': 3072,
                          'request_timeout_ms': 600000}
        for endpoint in ('/chat', '/chat/stream'):
            response = client.post(endpoint, json={'message': 'x' * 2000, 'history': []})
            assert response.status_code == 200
            assert facade.calls[-1]['max_tokens'] == 3072
            assert client.post(endpoint, json={'message': 'x'*4097, 'history': []}).status_code == 422
            assert client.post(endpoint, json={'message': 'x', 'history': [], 'max_tokens': 3073}).status_code == 422
        assert deadlines == [600]


@pytest.mark.parametrize('settings', [True, [], {'unknown': 1}, {'max_reply_tokens': True},
                                     {'max_context_bytes': 32769}, {'max_history_messages': 101},
                                     {'request_timeout_seconds': 0}, {'request_timeout_seconds': 1801},
                                     {'max_reply_tokens': 8193}, {'max_reply_tokens': 1.5}])
def test_invalid_settings_are_rejected(settings):
    with pytest.raises(ValueError):
        ChatSettings.from_mapping(settings)


def test_invalid_profile_closes_owned_application_once():
    closed = []
    app = SimpleNamespace(configuration=SimpleNamespace(defaults={'chat': {'max_reply_tokens': False}}),
                          close=lambda: closed.append(True))
    with pytest.raises(ValueError):
        with TestClient(create_api(application_factory=lambda **kwargs: app)):
            pass
    assert closed == [True]


def test_explicit_settings_override_profile_and_instances_are_isolated():
    app = SimpleNamespace(configuration=SimpleNamespace(defaults={'chat': {'max_reply_tokens': 1000}}))
    with TestClient(create_api(application=app, chat_settings={'max_reply_tokens': 600})) as first:
        with TestClient(create_api(application=app)) as second:
            assert first.get('/chat/config').json()['max_reply_tokens'] == 600
            assert second.get('/chat/config').json()['max_reply_tokens'] == 1000
