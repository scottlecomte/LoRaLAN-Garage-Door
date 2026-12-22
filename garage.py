# Executes authenticated commands on the Security+ driver, with policy.

import time
import proto


class Garage:
    def __init__(self, sp, cfg):
        self.sp = sp
        self.cfg = cfg
        self._last_door_cmd = None

    def execute(self, cmd):
        """Run a command name from proto.CMD_ACTIONS. Returns a result string."""
        act = proto.CMD_ACTIONS.get(cmd)
        if act is None:
            return "bad_cmd"
        kind, arg = act
        if kind == "door":
            if arg == "close" and not self.cfg.REMOTE_CLOSE_ENABLED:
                return "disabled"
            if arg == "open" and not self.cfg.REMOTE_OPEN_ENABLED:
                return "disabled"
            if arg == "toggle" and not (
                self.cfg.REMOTE_OPEN_ENABLED and self.cfg.REMOTE_CLOSE_ENABLED
            ):
                return "disabled"  # a toggle can move the door either way
            now = time.ticks_ms()
            if (
                self._last_door_cmd is not None
                and time.ticks_diff(now, self._last_door_cmd) < self.cfg.MIN_DOOR_CMD_GAP_MS
            ):
                return "busy"
            res = self.sp.door_action(arg)
            if res == "ok":
                self._last_door_cmd = now
            return res
        if kind == "light":
            return self.sp.light_action(arg)
        return self.sp.lock_action(arg)
