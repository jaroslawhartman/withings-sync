"""Regression tests for the TrainerRoad login; run with python -m unittest discover -s tests."""

import json
import unittest
from unittest.mock import patch

import requests

from withings_sync import trainerroad


def response(payload, status=200):
    result = requests.Response()
    result.status_code = status
    result._content = json.dumps(payload).encode()
    return result


class UserAgentTests(unittest.TestCase):
    def setUp(self):
        # Capture the headers the session actually sends, without network.
        self.sent_headers = []

        def fake_send(session, request, **kwargs):
            self.sent_headers.append(dict(request.headers))
            return response({"Success": True})

        send_patch = patch.object(requests.Session, "send", fake_send)
        send_patch.start()
        self.addCleanup(send_patch.stop)

    def test_login_does_not_send_python_requests_user_agent(self):
        # Cloudflare in front of www.trainerroad.com answers the default
        # python-requests User-Agent with 403.
        trainerroad.TrainerRoad("user", "secret").connect()

        user_agent = self.sent_headers[0]["User-Agent"]
        self.assertNotIn("python-requests", user_agent)
        self.assertTrue(user_agent.startswith("withings-sync/"))

    def test_user_agent_is_kept_for_later_requests(self):
        tr = trainerroad.TrainerRoad("user", "secret")
        tr.connect()
        tr._get(tr._profile_api_url)

        self.assertEqual(len(self.sent_headers), 2)
        self.assertEqual(self.sent_headers[0]["User-Agent"],
                         self.sent_headers[1]["User-Agent"])

    def test_user_agent_without_installed_package(self):
        with patch.object(trainerroad, "version",
                          side_effect=trainerroad.PackageNotFoundError):
            self.assertTrue(trainerroad._user_agent().startswith("withings-sync/dev "))


if __name__ == "__main__":
    unittest.main()
