from unified.web.router import route
from unified.web.config_api import _load_canonical_config
from unified.web.capture_api import capture_tools_for, picture as capture_picture


@route("GET", "/api/inspector/picture")
def handle_api_inspector_picture(self, data):
    try:
        data = capture_picture(_load_canonical_config(self.config_file_path), data.get("name", [""])[0])
        self._send_bytes(200, "image/png", data, cache_control="private, max-age=300")
    except (OSError, ValueError) as err:
        self._send_json(404, {"error": str(err)})
    return


@route("GET", "/api/inspector")
def handle_api_inspector(self, data):
    try:
        self._send_json(200, capture_tools_for(self.server).status(_load_canonical_config(self.config_file_path)))
    except (OSError, ValueError) as err:
        self._send_json(400, {"error": str(err)})
    return


@route("POST", "/api/inspector")
def post_api_inspector(self, data):
    try:
        cfg = _load_canonical_config(self.config_file_path)
        self._send_json(200, capture_tools_for(self.server).action(cfg, data))
    except (OSError, ValueError, RuntimeError) as err:
        self._send_json(400, {"error": str(err)})
    return
