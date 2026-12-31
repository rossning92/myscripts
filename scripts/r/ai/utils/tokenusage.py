from dataclasses import dataclass


def format_tokens(count: int) -> str:
    if count < 1000:
        return str(count)
    return f"{count / 1000:.1f}".removesuffix(".0") + "k"


@dataclass
class TokenUsage:
    total_tokens: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_input_tokens: int | None = None

    @property
    def total(self) -> int:
        return max(self.total_tokens, self.input_tokens + self.output_tokens)
