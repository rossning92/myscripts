from dataclasses import dataclass


def _format_tokens(count: int) -> str:
    if count < 1000:
        return str(count)
    return f"{count / 1000:.1f}".removesuffix(".0") + "k"


@dataclass
class UsageMetadata:
    total_tokens: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_creation_input_tokens: int = 0
    cache_read_input_tokens: int = 0

    def reset(self):
        self.total_tokens = 0
        self.input_tokens = 0
        self.output_tokens = 0
        self.cache_creation_input_tokens = 0
        self.cache_read_input_tokens = 0

    @property
    def total(self) -> int:
        return max(self.total_tokens, self.input_tokens + self.output_tokens)

    def __str__(self):
        s = _format_tokens(self.total)
        if self.cache_read_input_tokens:
            s += f" (cached={_format_tokens(self.cache_read_input_tokens)})"
        return s
