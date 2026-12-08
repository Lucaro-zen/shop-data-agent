class ToolError(Exception):
    def __init__(self, code: str, message: str, retryable: bool = False):
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable


class GuardrailError(ToolError):
    def __init__(self, message: str):
        super().__init__("security_violation", message, retryable=False)


class PlannerError(Exception):
    pass
