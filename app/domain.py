from app.policy import Failure


class DomainError(Exception):
    def __init__(
        self,
        code: str,
        message: str,
        suggested_next: str = "Review the cart and try again.",
    ):
        self.failure = Failure(code, message, suggested_next)
        super().__init__(code)
