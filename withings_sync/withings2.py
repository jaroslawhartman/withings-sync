"""This module takes care of the communication with Withings."""
from datetime import date, datetime
import logging
import json
import os
import time
import importlib.resources
import requests

log = logging.getLogger("withings")

HOME = os.environ.get("HOME", ".")
AUTHORIZE_URL = "https://account.withings.com/oauth2_user/authorize2"
TOKEN_URL = "https://wbsapi.withings.net/v2/oauth2"
GETMEAS_URL = "https://wbsapi.withings.net/measure?action=getmeas"


APP_CONFIG = os.environ.get(
    "WITHINGS_APP",
    importlib.resources.files(__package__) / "config/withings_app.json",
)
USER_CONFIG = os.environ.get("WITHINGS_USER", HOME + "/.withings_user.json")


class WithingsException(Exception):
    """Pass WithingsExceptions"""


RATE_LIMIT_STATUSES = (601,)


def _api_request(url, params, max_retries=3):
    """POST to the Withings API, retrying on rate limits and transient failures.

    Returns the parsed JSON when the API reports status 0. Raises
    WithingsException for any unrecoverable HTTP or API error.
    """
    if max_retries < 1:
        raise ValueError("max_retries must be at least 1")

    retry_delay = 1.0
    for attempt in range(max_retries):
        delay = retry_delay
        cause = None
        try:
            req = requests.post(url, params, timeout=30)
            req.raise_for_status()
            resp = req.json()
        except (requests.RequestException, ValueError) as err:
            cause = err
            error = f"Withings request failed: {err}"
            if isinstance(err, requests.HTTPError):
                http_status = (
                    err.response.status_code if err.response is not None else None
                )
                if http_status not in (408, 429, 500, 502, 503, 504):
                    raise WithingsException(error) from err
        else:
            status = resp.get("status")
            if status == 0:
                return resp

            error = (
                f"Withings API error (status {status}): "
                f"{resp.get('error', 'unknown error')} "
                "(see https://developer.withings.com/api-reference#section/Response-status)"
            )
            if status not in RATE_LIMIT_STATUSES:
                raise WithingsException(error)

            body = resp.get("body") or {}
            wait = body.get("wait_seconds")
            if isinstance(wait, (int, float)) and 0 <= wait < float("inf"):
                delay = wait

        if attempt == max_retries - 1:
            raise WithingsException(
                f"{error}; exhausted {max_retries} attempts"
            ) from cause

        log.warning("%s; retrying in %.1fs", error, delay)
        time.sleep(delay)
        retry_delay *= 2


class WithingsConfig:
    """This class takes care of the Withings config file"""

    config = {}
    config_file = ""

    def __init__(self, config_file):
        self.config_file = config_file
        self.read()

    def read(self):
        """reads config file"""
        try:
            with open(self.config_file, encoding="utf8") as configfile:
                self.config = json.load(configfile)
        except (ValueError, FileNotFoundError):
            log.error("Can't read config file %s", self.config_file)
            self.config = {}

    def write(self):
        """writes config file"""
        with open(self.config_file, "w", encoding="utf8") as configfile:
            json.dump(self.config, configfile, indent=4, sort_keys=True)


class WithingsOAuth2:
    """This class takes care of the Withings OAuth2 authentication"""

    app_config = user_config = None

    def __init__(self, config_folder=None):
        # Determine app config file path with fallback chain
        if config_folder:
            app_config_path = os.path.join(config_folder, "withings_app.json")
            if os.path.exists(app_config_path):
                log.info(f"Using app config from: {app_config_path}")
            else:
                # Expected for most users: the bundled default app config is used.
                log.info(f"App config not found at {app_config_path}, falling back to WITHINGS_APP env var or default")
                app_config_path = os.environ.get("WITHINGS_APP", APP_CONFIG)
        else:
            app_config_path = os.environ.get("WITHINGS_APP", APP_CONFIG)
        
        log.info(f"Loading app config from: {app_config_path}")
        app_cfg = WithingsConfig(app_config_path)
        self.app_config = app_cfg.config

        # Determine user config file path
        if config_folder:
            user_config_path = os.path.join(config_folder, ".withings_user.json")
            # Always use the new path when config_folder is specified
            # The directory will be created when needed
        else:
            user_config_path = USER_CONFIG
        
        self.user_cfg = WithingsConfig(user_config_path)
        self.user_config = self.user_cfg.config
        
        if config_folder and not os.path.exists(user_config_path):
            legacy_path = HOME + "/.withings_user.json"
            if os.path.exists(legacy_path):
                log.info(f"Using new config folder: {user_config_path}")
                log.info(f"If you want to use existing credentials, copy from: {legacy_path}")

        if not self.user_config.get("access_token"):
            if not self.user_config.get("authentification_code"):
                self.user_config[
                    "authentification_code"
                ] = self.get_authenticationcode()
            try:
                self.get_accesstoken()
            except Exception as e:
                log.warning("Could not get access-token. Trying to renew auth_code")
                self.user_config[
                    "authentification_code"
                ] = self.get_authenticationcode()
                self.get_accesstoken()


        self.refresh_accesstoken()

        self.user_cfg.write()

    def update_config(self):
        """updates config file"""
        self.user_cfg.write()

    def get_authenticationcode(self):
        """get Withings authentication code"""
        params = {
            "response_type": "code",
            "client_id": self.app_config["client_id"],
            "state": "OK",
            "scope": "user.metrics",
            "redirect_uri": self.app_config["callback_url"],
        }

        log.warning(
            "User interaction needed to get Authentification " "Code from Withings!"
        )
        log.warning("")
        log.warning(
            "Open the following URL in your web browser and copy back "
            "the token. You will have *30 seconds* before the "
            "token expires. HURRY UP!"
        )
        log.warning("(This is one-time activity)")
        log.warning("")

        url = AUTHORIZE_URL + "?"

        for key, value in params.items():
            url = url + key + "=" + value + "&"

        log.warning(url)
        log.warning("")

        authentification_code = input("Token : ")

        return authentification_code

    def _request_token(self, params):
        """Request and validate OAuth tokens before callers update saved state.

        Withings reports API errors through a non-zero JSON status, even
        with HTTP 200. Successful responses must contain both tokens and a
        user ID. Reject incomplete responses rather than overwriting saved
        credentials with None. Do not retry requests that may rotate tokens.
        """
        try:
            req = requests.post(TOKEN_URL, params, timeout=30)
            req.raise_for_status()
            resp = req.json()
        except (requests.RequestException, ValueError) as err:
            raise WithingsException(f"Withings token request failed: {err}") from err

        if not isinstance(resp, dict):
            raise WithingsException("Withings token response must be a JSON object")

        status = resp.get("status")
        body = resp.get("body")
        if status != 0:
            error = resp.get("error")
            if not isinstance(error, str) or not error:
                error = body.get("error") if isinstance(body, dict) else None
            if not isinstance(error, str) or not error:
                error = "no error message provided"
            raise WithingsException(
                f"Withings token request rejected (status {status}): "
                f"{error}. See "
                "http://developer.withings.com/api-reference#section/Response-status "
                "for what this status means. If the stored refresh token is the "
                "cause (e.g. it was already used/rotated elsewhere), a fresh "
                "interactive authorization is required -- delete the stored "
                "user config and re-run interactively."
            )

        if not isinstance(body, dict):
            raise WithingsException(
                "Withings token response body must be a JSON object"
            )
        for field in ("access_token", "refresh_token"):
            if not isinstance(body.get(field), str) or not body[field]:
                raise WithingsException(
                    f"Withings token response requires a non-empty {field} string"
                )
        if body.get("userid") is None:
            raise WithingsException("Withings token response requires a userid")

        return body

    def get_accesstoken(self):
        """get Withings access token"""
        log.info("Get Access Token")

        params = {
            "action": "requesttoken",
            "grant_type": "authorization_code",
            "client_id": self.app_config["client_id"],
            "client_secret": self.app_config["consumer_secret"],
            "code": self.user_config["authentification_code"],
            "redirect_uri": self.app_config["callback_url"],
        }

        body = self._request_token(params)

        self.user_config.update(
            {
                field: body[field]
                for field in ("access_token", "refresh_token", "userid")
            }
        )

    def refresh_accesstoken(self):
        """refresh Withings access token"""
        log.info("Refresh Access Token")

        params = {
            "action": "requesttoken",
            "grant_type": "refresh_token",
            "client_id": self.app_config["client_id"],
            "client_secret": self.app_config["consumer_secret"],
            "refresh_token": self.user_config["refresh_token"],
        }

        body = self._request_token(params)

        self.user_config.update(
            {
                field: body[field]
                for field in ("access_token", "refresh_token", "userid")
            }
        )


class WithingsAccount:
    """This class gets measurements from Withings"""

    def __init__(self, config_folder=None):
        self.withings = WithingsOAuth2(config_folder=config_folder)

    def get_lastsync(self):
        """get last sync timestamp"""
        if not self.withings.user_config.get("last_sync"):
            return int(time.mktime(date.today().timetuple()))
        return self.withings.user_config["last_sync"]

    def set_lastsync(self):
        """set last sync timestamp"""
        self.withings.user_config["last_sync"] = int(time.time())
        log.info("Saving Last Sync")
        self.withings.update_config()

    def get_lastsync_tr(self):
        """get last TrainerRoad sync timestamp"""
        if not self.withings.user_config.get("last_sync_tr"):
            return int(time.mktime(date.today().timetuple()))
        return self.withings.user_config["last_sync_tr"]

    def set_lastsync_tr(self):
        """set last TrainerRoad sync timestamp"""
        self.withings.user_config["last_sync_tr"] = int(time.time())
        log.info("Saving Last TR Sync")
        self.withings.update_config()

    def get_measurements(self, startdate, enddate):
        """get Withings measurements"""
        log.info("Get Measurements")

        params = {
            "access_token": self.withings.user_config["access_token"],
            # 'meastype': MEASTYPE_WEIGHT,
            "category": 1,
            "startdate": startdate,
            "enddate": enddate,
        }

        measurements = _api_request(GETMEAS_URL, params)
        self.last_measurements_json = measurements

        log.debug("Measurements received")
        return [
            WithingsMeasureGroup(g)
            for g in measurements.get("body", {}).get("measuregrps", [])
        ]

    def get_height(self):
        """get height from Withings"""
        height = None
        height_timestamp = None
        height_group = None

        log.debug("Get Height")

        params = {
            "access_token": self.withings.user_config["access_token"],
            "meastype": WithingsMeasure.TYPE_HEIGHT,
            "category": 1,
        }

        try:
            measurements = _api_request(GETMEAS_URL, params)
        except WithingsException as err:
            log.warning("Could not fetch height: %s", err)
            return None

        log.debug("Height received")

        # there could be multiple height records. use the latest one
        for record in measurements.get("body", {}).get("measuregrps", []):
            height_group = WithingsMeasureGroup(record)
            if height is not None:
                if height_timestamp is not None:
                    if height_group.get_datetime() > height_timestamp:
                        height = height_group.get_height()
            else:
                height = height_group.get_height()
                height_timestamp = height_group.get_datetime()

        return height


class WithingsMeasureGroup:
    """This class takes care of the group measurement functions"""

    def __init__(self, measuregrp):
        self._raw_data = measuregrp
        self.grpid = measuregrp.get("grpid")
        self.attrib = measuregrp.get("attrib")
        self.date = measuregrp.get("date")
        self.category = measuregrp.get("category")
        self.measures = [WithingsMeasure(m) for m in measuregrp["measures"]]

    def __iter__(self):
        for measure in self.measures:
            yield measure

    def __len__(self):
        return len(self.measures)

    def get_datetime(self):
        """convenient function to get date & time"""
        return datetime.fromtimestamp(self.date)

    def get_raw_data(self):
        """convenient function to get raw data"""
        return self.measures

    def get_weight(self):
        """convenient function to get weight"""
        for measure in self.measures:
            if measure.type == WithingsMeasure.TYPE_WEIGHT:
                return round(measure.get_value(), 2)
        return None

    def get_height(self):
        """convenient function to get height"""
        for measure in self.measures:
            if measure.type == WithingsMeasure.TYPE_HEIGHT:
                return round(measure.get_value(), 2)
        return None

    def get_fat_free_mass(self):
        """convenient function to get fat free mass"""
        for measure in self.measures:
            if measure.type == WithingsMeasure.TYPE_FAT_FREE_MASS:
                return round(measure.get_value(), 2)
        return None

    def get_fat_ratio(self):
        """convenient function to get fat ratio"""
        for measure in self.measures:
            if measure.type == WithingsMeasure.TYPE_FAT_RATIO:
                return round(measure.get_value(), 2)
        return None

    def get_fat_mass_weight(self):
        """convenient function to get fat mass weight"""
        for measure in self.measures:
            if measure.type == WithingsMeasure.TYPE_FAT_MASS_WEIGHT:
                return round(measure.get_value(), 2)
        return None

    def get_diastolic_blood_pressure(self):
        """convenient function to get diastolic blood pressure"""
        for measure in self.measures:
            if measure.type == WithingsMeasure.TYPE_DIASTOLIC_BLOOD_PRESSURE:
                return round(measure.get_value(), 2)
        return None

    def get_systolic_blood_pressure(self):
        """convenient function to get systolic blood pressure"""
        for measure in self.measures:
            if measure.type == WithingsMeasure.TYPE_SYSTOLIC_BLOOD_PRESSURE:
                return round(measure.get_value(), 2)
        return None

    def get_heart_pulse(self):
        """convenient function to get heart pulse"""
        for measure in self.measures:
            if measure.type == WithingsMeasure.TYPE_HEART_PULSE:
                return round(measure.get_value(), 2)
        return None

    def get_temperature(self):
        """convenient function to get temperature"""
        for measure in self.measures:
            if measure.type == WithingsMeasure.TYPE_TEMPERATURE:
                return round(measure.get_value(), 2)
        return None

    def get_sp02(self):
        """convenient function to get sp02"""
        for measure in self.measures:
            if measure.type == WithingsMeasure.TYPE_SP02:
                return round(measure.get_value(), 2)
        return None

    def get_body_temperature(self):
        """convenient function to get body temperature"""
        for measure in self.measures:
            if measure.type == WithingsMeasure.TYPE_BODY_TEMPERATURE:
                return round(measure.get_value(), 2)
        return None

    def get_skin_temperature(self):
        """convenient function to get skin temperature"""
        for measure in self.measures:
            if measure.type == WithingsMeasure.TYPE_SKIN_TEMPERATURE:
                return round(measure.get_value(), 2)
        return None

    def get_muscle_mass(self):
        """convenient function to get muscle mass"""
        for measure in self.measures:
            if measure.type == WithingsMeasure.TYPE_MUSCLE_MASS:
                return round(measure.get_value(), 2)
        return None

    def get_hydration(self):
        """convenient function to get hydration"""
        for measure in self.measures:
            if measure.type == WithingsMeasure.TYPE_HYDRATION:
                return round(measure.get_value(), 2)
        return None

    def get_bone_mass(self):
        """convenient function to get bone mass"""
        for measure in self.measures:
            if measure.type == WithingsMeasure.TYPE_BONE_MASS:
                return round(measure.get_value(), 2)
        return None

    def get_pulse_wave_velocity(self):
        """convenient function to get pulse wave velocity"""
        for measure in self.measures:
            if measure.type == WithingsMeasure.TYPE_PULSE_WAVE_VELOCITY:
                return round(measure.get_value(), 2)
        return None


class WithingsMeasure:
    """This class takes care of the individual measurements"""

    TYPE_WEIGHT = 1
    TYPE_HEIGHT = 4
    TYPE_FAT_FREE_MASS = 5
    TYPE_FAT_RATIO = 6
    TYPE_FAT_MASS_WEIGHT = 8
    TYPE_DIASTOLIC_BLOOD_PRESSURE = 9
    TYPE_SYSTOLIC_BLOOD_PRESSURE = 10
    TYPE_HEART_PULSE = 11
    TYPE_TEMPERATURE = 12
    TYPE_SP02 = 54
    TYPE_BODY_TEMPERATURE = 71
    TYPE_SKIN_TEMPERATURE = 73
    TYPE_MUSCLE_MASS = 76
    TYPE_HYDRATION = 77
    TYPE_BONE_MASS = 88
    TYPE_PULSE_WAVE_VELOCITY = 91
    TYPE_VO2MAX = 123
    TYPE_QRS_INTERVAL = 135
    TYPE_PR_INTERVAL = 136
    TYPE_QT_INTERVAL = 137
    TYPE_CORRECTED_QT_INTERVAL = 138
    TYPE_ATRIAL_FIBRILLATION_PPG = 139
    TYPE_FAT_MASS_SEGMENTS = 174
    TYPE_EXTRACELLULAR_WATER = 168
    TYPE_INTRACELLULAR_WATER = 169
    TYPE_VISCERAL_FAT = 170
    TYPE_MUSCLE_MASS_SEGMENTS = 175
    TYPE_VASCULAR_AGE = 155
    TYPE_ATRIAL_FIBRILLATION = 130
    TYPE_NERVE_HEALTH_LEFT_FOOT = 158
    TYPE_NERVE_HEALTH_RIGHT_FOOT = 159
    TYPE_NERVE_HEALTH_FEET = 167
    TYPE_ELECTRODERMAL_ACTIVITY_FEET = 196
    TYPE_ELECTRODERMAL_ACTIVITY_LEFT_FOOT = 197
    TYPE_ELECTRODERMAL_ACTIVITY_RIGHT_FOOT = 198

    withings_table = {
        TYPE_WEIGHT: ["Weight", "kg"],
        TYPE_HEIGHT: ["Height", "meter"],
        TYPE_FAT_FREE_MASS: ["Fat Free Mass", "kg"],
        TYPE_FAT_RATIO: ["Fat Ratio", "%"],
        TYPE_FAT_MASS_WEIGHT: ["Fat Mass Weight", "kg"],
        TYPE_DIASTOLIC_BLOOD_PRESSURE: ["Diastolic Blood Pressure", "mmHg"],
        TYPE_SYSTOLIC_BLOOD_PRESSURE: ["Systolic Blood Pressure", "mmHg"],
        TYPE_HEART_PULSE: ["Heart Pulse", "bpm"],
        TYPE_TEMPERATURE: ["Temperature", "celsius"],
        TYPE_SP02: ["SP02", "%"],
        TYPE_BODY_TEMPERATURE: ["Body Temperature", "celsius"],
        TYPE_SKIN_TEMPERATURE: ["Skin Temperature", "celsius"],
        TYPE_MUSCLE_MASS: ["Muscle Mass", "kg"],
        TYPE_HYDRATION: ["Hydration", "kg"],
        TYPE_BONE_MASS: ["Bone Mass", "kg"],
        TYPE_PULSE_WAVE_VELOCITY: ["Pulse Wave Velocity", "m/s"],
        TYPE_VO2MAX: ["VO2 max", "ml/min/kg"],
        TYPE_QRS_INTERVAL: ["QRS interval duration based on ECG signal", "ms"],
        TYPE_PR_INTERVAL: ["PR interval duration based on ECG signal", "ms"],
        TYPE_QT_INTERVAL: ["QT interval duration based on ECG signal", "ms"],
        TYPE_CORRECTED_QT_INTERVAL: ["Corrected QT interval duration based on ECG signal", "ms"],
        TYPE_ATRIAL_FIBRILLATION_PPG: ["Atrial fibrillation result from PPG", "ms"],
        TYPE_FAT_MASS_SEGMENTS: ["Fat Mass for segments in mass unit", "kg"],
        TYPE_EXTRACELLULAR_WATER: ["Extracellular Water", "kg"],
        TYPE_INTRACELLULAR_WATER: ["Intracellular Water", "kg"],
        TYPE_VISCERAL_FAT: ["Extracellular Water", "kg"],
        TYPE_MUSCLE_MASS_SEGMENTS: ["Muscle Mass for segments in mass unit", "kg"],
        TYPE_VASCULAR_AGE: ["Vascular age", "years"],
        TYPE_ATRIAL_FIBRILLATION: ["Atrial fibrillation result", "ms"],
        TYPE_NERVE_HEALTH_LEFT_FOOT: ["Nerve Health Score left foot", ""],
        TYPE_NERVE_HEALTH_RIGHT_FOOT: ["Nerve Health Score right foot", ""],
        TYPE_NERVE_HEALTH_FEET: ["Nerve Health Score feet", ""],
        TYPE_ELECTRODERMAL_ACTIVITY_FEET: ["Electrodermal activity feet", ""],
        TYPE_ELECTRODERMAL_ACTIVITY_LEFT_FOOT: ["Electrodermal activity left foot", ""],
        TYPE_ELECTRODERMAL_ACTIVITY_RIGHT_FOOT: ["Electrodermal activity right foot", ""],
    }

    def __init__(self, measure):
        self._raw_data = measure
        self.value = measure.get("value")
        self.type = measure.get("type")
        self.unit = measure.get("unit")
        self.type_s = self.withings_table.get(self.type, ["unknown", ""])[0]
        self.unit_s = self.withings_table.get(self.type, ["unknown", ""])[1]

    def __str__(self):
        return f"{self.type_s}: {self.get_value()} {self.unit_s}"

    def json_dict(self):
        return { f"{self.type_s.replace(' ','_')}": { "Value": round(self.get_value(), 2), "Unit": f'{self.unit_s}'}}

    def get_value(self):
        """get value"""
        return self.value * pow(10, self.unit)
