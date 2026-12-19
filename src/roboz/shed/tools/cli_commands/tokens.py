"""Validate tagged arguments against command token policies."""

import re

from .contracts import ParsedCommand, CommandSpec, Token, TokenRule

END_OPTIONS = TokenRule(
    tag="FLG", pattern=re.compile(r"--"), option="--", ends_options=True
)
PATH_TOKEN = TokenRule(tag="PTH", pattern=re.compile(r"[^?\[\]\x00]+", re.DOTALL))


def _matching_rule(token: Token, spec: CommandSpec) -> TokenRule:
    value, tag = token
    for rule in spec.allowed:
        if tag == rule.tag and rule.pattern.fullmatch(value):
            return rule
    raise ValueError(f"Unsupported {tag} token for {spec.name}: {value!r}")


def _expand_short_flags(tokens: list[Token], spec: CommandSpec) -> list[Token]:
    """Keep explicitly supported spellings such as rg -uu intact."""
    expanded: list[Token] = []
    for token in tokens:
        value, tag = token
        if tag != "FLG" or not re.fullmatch(r"-[a-zA-Z]{2,}", value) or any(
            rule.tag == tag and rule.pattern.fullmatch(value) for rule in spec.allowed
        ):
            expanded.append(token)
            continue
        if len(value) - 1 > len(spec.allowed):
            raise ValueError(f"Too many combined flags for {spec.name}")
        if spec.name == "sed" and "i" in value:
            raise ValueError("Pass sed -i separately to avoid a backup suffix")
        for letter in value[1:]:
            flag: Token = ("-" + letter, "FLG")
            rule = _matching_rule(flag, spec)
            if rule.option is None or rule.takes is not None:
                raise ValueError(f"Cannot combine {flag[0]} with other flags")
            expanded.append(flag)
    return expanded


def _parse_arguments(
    tokens: list[Token], spec: CommandSpec
) -> ParsedCommand:
    """Dispatch argument tokens to operands or options, consuming option values."""
    operands: list[int] = []
    options: dict[str, int] = {}
    options_ended = False
    arguments = iter(enumerate(tokens[1:], start=1))
    for index, token in arguments:
        rule = _matching_rule(token, spec)
        if rule.option is None:
            operands.append(index)
            continue
        if options_ended:
            raise ValueError("Options are not allowed after the option terminator")
        if operands:
            raise ValueError("Place flags before positional operands")
        if rule.option in options:
            raise ValueError(f"Repeated option: {rule.option}")
        options[rule.option] = index
        options_ended = rule.ends_options
        if rule.takes is None:
            continue
        following = next(arguments, None)
        if following is None or following[1][1] != rule.takes:
            raise ValueError(f"{token[0]} requires a following {rule.takes} token")
        _matching_rule(following[1], spec)
    return ParsedCommand(tokens, operands, options)


def validate_tokens(
    tokens: list[Token], spec: CommandSpec
) -> ParsedCommand:
    """Validate the command token, argument syntax, and global option conflicts."""
    if not tokens or tokens[0] != spec.command:
        raise ValueError(f"First token must be {list(spec.command)!r}")
    parsed = _parse_arguments(_expand_short_flags(tokens, spec), spec)
    for left, right in spec.forbidden_pairs:
        if left in parsed.options and right in parsed.options:
            raise ValueError(f"Options {left} and {right} cannot be used together")
    return parsed
