"""Normalized, provider-agnostic types for chat completions.

Every provider adapter translates to and from these models. Nothing
provider-shaped leaks into the router, tracing, or environments.

Examples:
    >>> from plural.types import Message, ChatRequest
    >>> req = ChatRequest(
    ...     model="openai/gpt-4o-mini",
    ...     messages=[Message(role="user", content="Hello")],
    ... )
    >>> req.model
    'openai/gpt-4o-mini'
"""

from __future__ import annotations

import base64
from collections.abc import Mapping
from enum import Enum
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class Role(str, Enum):
    """Chat message role."""

    SYSTEM = "system"
    USER = "user"
    ASSISTANT = "assistant"
    TOOL = "tool"


class FinishReason(str, Enum):
    """Why generation stopped."""

    STOP = "stop"
    LENGTH = "length"
    TOOL_CALLS = "tool_calls"
    CONTENT_FILTER = "content_filter"
    ERROR = "error"
    UNKNOWN = "unknown"


class TextContent(BaseModel):
    """A text content part.

    Attributes:
        type: Discriminator; always ``"text"``.
        text: The text content.
        cache_control: A prompt-cache breakpoint, such as ``{"type": "ephemeral"}``:
            the prompt up to and including this part may be cached. Anthropic
            honours it; hosts that cache on their own never receive it.
    """

    type: Literal["text"] = "text"
    text: str
    cache_control: dict[str, Any] | None = None


class ImageContent(BaseModel):
    """An image content part (URL or base64 data URL).

    OpenAI's nested form, ``{"type": "image_url", "image_url": {"url": ...}}``,
    is accepted too, so a request any OpenAI client writes validates as is.

    Attributes:
        type: Discriminator; always ``"image_url"``.
        url: HTTP(S) URL or ``data:`` URL for the image.
        detail: Optional detail hint for vision models.

    Examples:
        >>> ImageContent.model_validate(
        ...     {"type": "image_url", "image_url": {"url": "https://x/a.png"}}
        ... ).url
        'https://x/a.png'
    """

    type: Literal["image_url"] = "image_url"
    url: str
    detail: Literal["auto", "low", "high"] | None = None

    @model_validator(mode="before")
    @classmethod
    def _openai_shape(cls, data: Any) -> Any:
        if isinstance(data, Mapping) and isinstance(data.get("image_url"), Mapping):
            nested = data["image_url"]
            flat = {key: value for key, value in data.items() if key != "image_url"}
            flat.setdefault("url", nested.get("url"))
            if nested.get("detail") is not None:
                flat.setdefault("detail", nested["detail"])
            return flat
        return data

    def openai_part(self) -> dict[str, Any]:
        """The part as OpenAI-compatible hosts expect it, with the URL nested.

        Returns:
            ``{"type": "image_url", "image_url": {"url": ..., "detail": ...}}``.
        """
        image: dict[str, Any] = {"url": self.url}
        if self.detail is not None:
            image["detail"] = self.detail
        return {"type": "image_url", "image_url": image}

    def inline(self) -> tuple[str, str] | None:
        """The media type and base64 data of a ``data:`` URL.

        Returns:
            ``(media_type, base64_data)``, or ``None`` for a URL that is not
            inline base64 data.

        Examples:
            >>> ImageContent(url="data:image/png;base64,iVBO").inline()
            ('image/png', 'iVBO')
            >>> ImageContent(url="https://x/a.png").inline() is None
            True
        """
        if not self.url.startswith("data:"):
            return None
        header, sep, data = self.url[5:].partition(",")
        media, _, encoding = header.partition(";")
        if not sep or encoding.lower() != "base64":
            return None
        return (media.strip().lower() or "application/octet-stream"), data


class AudioContent(BaseModel):
    """An audio content part.

    Attributes:
        type: Discriminator; always ``"input_audio"``.
        data: Base64-encoded audio bytes.
        format: Audio format such as ``"wav"`` or ``"mp3"``.
    """

    type: Literal["input_audio"] = "input_audio"
    data: str
    format: str = "wav"


class FileContent(BaseModel):
    """A file content part: a document, an image, or a recording.

    The bytes travel inline as base64 ``data`` or as a ``url``: a ``data:``
    URL, or a ``plural-blob:sha256:<hex>`` reference to a project blob that the
    hosted gateway resolves. A host that reads the file's type natively gets it
    as is; anything else is converted to text by :mod:`plural.files` before it
    is sent, or refused. OpenAI's shape, ``{"type": "file", "file":
    {"filename": ..., "file_data": "data:..."}}``, is accepted too.

    Attributes:
        type: Discriminator; always ``"file"``.
        name: File name, used to label converted text and by hosts that ask.
        media_type: MIME type. Taken from a ``data:`` URL when not given.
        data: Base64-encoded bytes.
        url: A ``data:`` URL or ``plural-blob:`` reference, when ``data`` is
            not set.

    Examples:
        >>> part = FileContent.model_validate(
        ...     {
        ...         "type": "file",
        ...         "file": {"filename": "a.pdf", "file_data": "data:application/pdf;base64,JVBE"},
        ...     }
        ... )
        >>> part.name, part.inline()
        ('a.pdf', ('application/pdf', 'JVBE'))
    """

    type: Literal["file"] = "file"
    name: str | None = None
    media_type: str | None = None
    data: str | None = None
    url: str | None = None

    @classmethod
    def from_bytes(
        cls, data: bytes, *, media_type: str | None = None, name: str | None = None
    ) -> FileContent:
        """A part carrying ``data`` inline.

        Args:
            data: The file's bytes.
            media_type: Its MIME type; taken from ``name`` when not given.
            name: Its file name.

        Returns:
            The part.

        Examples:
            >>> FileContent.from_bytes(b"%PDF", name="A-201.pdf").media_type
            'application/pdf'
        """
        if media_type is None and name:
            from plural.blobs import content_type_for

            media_type = content_type_for(name)
        return cls(
            name=name,
            media_type=media_type or "application/octet-stream",
            data=base64.b64encode(data).decode("ascii"),
        )

    @classmethod
    def from_path(cls, path: str | Path, *, media_type: str | None = None) -> FileContent:
        """A part carrying a file's bytes inline, named after it.

        Returns:
            The part.
        """
        location = Path(path)
        return cls.from_bytes(location.read_bytes(), media_type=media_type, name=location.name)

    def raw(self) -> bytes:
        """The decoded bytes of an inline part.

        Returns:
            The bytes.

        Raises:
            ValueError: For a ``plural-blob:`` reference, which only the
                hosted gateway resolves.
        """
        inline = self.inline()
        if inline is None:
            raise ValueError("this file part is a blob reference, not inline bytes")
        return base64.b64decode(inline[1])

    @model_validator(mode="before")
    @classmethod
    def _openai_shape(cls, data: Any) -> Any:
        if isinstance(data, Mapping) and isinstance(data.get("file"), Mapping):
            nested = data["file"]
            flat = {key: value for key, value in data.items() if key != "file"}
            if nested.get("filename") is not None:
                flat.setdefault("name", nested["filename"])
            if nested.get("file_data") is not None:
                flat.setdefault("url", nested["file_data"])
            return flat
        return data

    @model_validator(mode="after")
    def _has_bytes(self) -> FileContent:
        if (self.data is None) == (self.url is None):
            msg = "a file part needs exactly one of 'data' or 'url'"
            raise ValueError(msg)
        if self.media_type is None and (inline := self.inline()) is not None:
            self.media_type = inline[0]
        if self.media_type is not None:
            self.media_type = self.media_type.strip().lower()
        return self

    def inline(self) -> tuple[str, str] | None:
        """The media type and base64 bytes, when they travel inline.

        Returns:
            ``(media_type, base64_data)``, or ``None`` for a blob reference.
        """
        if self.data is not None:
            return (self.media_type or "application/octet-stream"), self.data
        if self.url is None or not self.url.startswith("data:"):
            return None
        return ImageContent(url=self.url).inline()


ContentPart = TextContent | ImageContent | AudioContent | FileContent


class FunctionDefinition(BaseModel):
    """JSON-schema function definition for tool calling.

    Attributes:
        name: Function name exposed to the model.
        description: Human-readable description of the function.
        parameters: JSON Schema object describing the parameters.
        strict: Whether to request strict schema adherence when supported.
    """

    name: str
    description: str | None = None
    parameters: dict[str, Any] = Field(default_factory=dict)
    strict: bool | None = None


class Tool(BaseModel):
    """A tool the model may call.

    Attributes:
        type: Tool type; currently only ``"function"``.
        function: The function definition.

    Examples:
        >>> tool = Tool(
        ...     function=FunctionDefinition(
        ...         name="lookup_order",
        ...         description="Look up an order by id",
        ...         parameters={
        ...             "type": "object",
        ...             "properties": {"order_id": {"type": "string"}},
        ...             "required": ["order_id"],
        ...         },
        ...     )
        ... )
        >>> tool.function.name
        'lookup_order'
    """

    type: Literal["function"] = "function"
    function: FunctionDefinition


class FunctionCall(BaseModel):
    """A function invocation requested by the model.

    Attributes:
        name: Function name to call.
        arguments: JSON-encoded argument object as a string.
    """

    name: str
    arguments: str


class ToolCall(BaseModel):
    """A tool call in an assistant message.

    Attributes:
        id: Provider-assigned call id used to correlate tool responses.
        type: Tool type; currently only ``"function"``.
        function: The function call payload.
        extra_content: Opaque provider data that must be sent back with the
            call on the next turn, keyed by provider, such as Gemini's
            ``{"google": {"thought_signature": ...}}``. Gemini rejects a replayed
            function call without its signature.
    """

    id: str
    type: Literal["function"] = "function"
    function: FunctionCall
    extra_content: dict[str, Any] | None = None


class Message(BaseModel):
    """A single chat message.

    Attributes:
        role: Message role.
        content: Text content, a list of content parts, or ``None`` when the
            message only carries tool calls.
        name: Optional participant name.
        tool_calls: Tool calls requested by the assistant, if any.
        tool_call_id: Id of the tool call this message responds to (tool role).
        reasoning: Reasoning ("thinking") text the model produced before its
            answer. Separate from ``content`` because callers usually render it
            differently, and some hosts bill it as output tokens.
        reasoning_signature: Host-issued attestation for ``reasoning``.
            Anthropic and Bedrock reject a thinking block replayed without it,
            so it has to survive a round trip.

    OpenAI's ``developer`` role is read as ``system``: it is the same
    instruction slot, and other providers know only ``system``.

    Examples:
        >>> Message(role="user", content="Hello").role
        'user'
        >>> Message(role="developer", content="Be brief.").role
        'system'
    """

    model_config = ConfigDict(use_enum_values=True)

    role: Role | Literal["system", "user", "assistant", "tool"]

    @field_validator("role", mode="before")
    @classmethod
    def _developer_is_system(cls, value: Any) -> Any:
        return "system" if value == "developer" else value

    content: str | list[ContentPart] | None = None
    name: str | None = None
    tool_calls: list[ToolCall] | None = None
    tool_call_id: str | None = None
    reasoning: str | None = None
    reasoning_signature: str | None = None


class ResponseFormat(BaseModel):
    """Structured output / response format request.

    Attributes:
        type: Format type such as ``"text"``, ``"json_object"``, or ``"json_schema"``.
        json_schema: Schema payload when ``type`` is ``"json_schema"``.
    """

    type: Literal["text", "json_object", "json_schema"] = "text"
    json_schema: dict[str, Any] | None = None


class ProviderPreferences(BaseModel):
    """OpenRouter-compatible provider routing preferences.

    Attributes:
        order: Provider slugs to try in order.
        allow_fallbacks: Whether to allow backup providers.
        require_parameters: Only use providers that support all request params.
        data_collection: Whether to allow providers that may store data.
        only: Allow-list of provider slugs.
        ignore: Deny-list of provider slugs.
        sort: Sort key such as ``"price"``, ``"latency"``, or ``"throughput"``.
        max_price: Maximum price constraints for prompt/completion tokens.
    """

    order: list[str] | None = None
    allow_fallbacks: bool = True
    require_parameters: bool = False
    data_collection: Literal["allow", "deny"] | None = None
    only: list[str] | None = None
    ignore: list[str] | None = None
    sort: str | dict[str, Any] | None = None
    max_price: dict[str, float] | None = None


class ChatRequest(BaseModel):
    """A normalized chat completion request.

    Attributes:
        model: Primary model id in ``author/slug`` form.
        messages: Conversation messages.
        models: Optional fallback model chain (tried in order after ``model``).
        temperature: Sampling temperature.
        top_p: Nucleus sampling parameter.
        max_tokens: Maximum tokens to generate.
        stop: Stop sequence(s).
        tools: Tools available to the model.
        tool_choice: Tool selection strategy or a forced tool.
        response_format: Structured output request.
        stream: Whether to stream the response.
        seed: Deterministic seed when supported.
        user: End-user identifier for abuse detection / analytics.
        provider: Provider routing preferences.
        metadata: Arbitrary request metadata propagated into traces.
        extra: Provider-specific passthrough fields.

    Examples:
        >>> ChatRequest(
        ...     model="anthropic/claude-sonnet-4",
        ...     messages=[Message(role="user", content="Hi")],
        ... ).temperature is None
        True
    """

    model: str
    messages: list[Message]
    models: list[str] | None = None
    temperature: float | None = None
    top_p: float | None = None
    max_tokens: int | None = None
    stop: str | list[str] | None = None
    tools: list[Tool] | None = None
    tool_choice: str | dict[str, Any] | None = None
    response_format: ResponseFormat | None = None
    stream: bool = False
    seed: int | None = None
    user: str | None = None
    provider: ProviderPreferences | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    extra: dict[str, Any] = Field(default_factory=dict)


class Usage(BaseModel):
    """Token usage for a completion.

    Attributes:
        prompt_tokens: Input token count.
        completion_tokens: Output token count. Includes reasoning tokens when the
            provider bills them as output.
        total_tokens: Sum of prompt and completion tokens.
        cost: Estimated USD cost when known.
        reasoning_tokens: How many completion tokens were reasoning, when the
            provider reports the split. ``None`` means unreported, not zero.
        cache_read_tokens: How many prompt tokens were served from the host's
            prompt cache. Always a subset of ``prompt_tokens``.
        cache_write_tokens: How many prompt tokens were written to the host's
            prompt cache. Always a subset of ``prompt_tokens``.
        cache_write_long_tokens: How many of ``cache_write_tokens`` were written
            with a long-lived cache (Anthropic's one-hour TTL), which bills higher.
    """

    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    cost: float | None = None
    reasoning_tokens: int | None = None
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    cache_write_long_tokens: int = 0

    @classmethod
    def from_counts(
        cls,
        prompt: int,
        completion: int,
        cost: float | None = None,
        *,
        reasoning_tokens: int | None = None,
        cache_read_tokens: int = 0,
        cache_write_tokens: int = 0,
        cache_write_long_tokens: int = 0,
    ) -> Usage:
        """Build a :class:`Usage` from prompt/completion counts.

        Args:
            prompt: Prompt token count, including any cached tokens.
            completion: Completion token count.
            cost: Optional USD cost.
            reasoning_tokens: Reasoning tokens included in ``completion``, when reported.
            cache_read_tokens: Prompt tokens read from the host's cache.
            cache_write_tokens: Prompt tokens written to the host's cache.
            cache_write_long_tokens: Cache writes with a long-lived TTL.

        Returns:
            A populated :class:`Usage` instance.

        Examples:
            >>> Usage.from_counts(10, 5).total_tokens
            15
        """
        return cls(
            prompt_tokens=prompt,
            completion_tokens=completion,
            total_tokens=prompt + completion,
            cost=cost,
            reasoning_tokens=reasoning_tokens,
            cache_read_tokens=min(cache_read_tokens, prompt),
            cache_write_tokens=min(cache_write_tokens, max(prompt - cache_read_tokens, 0)),
            cache_write_long_tokens=min(cache_write_long_tokens, cache_write_tokens),
        )


def cached_prompt_tokens_of(raw: Mapping[str, Any] | None) -> tuple[int, int]:
    """Cache reads and writes a host reported inside its prompt count.

    OpenAI Chat Completions and the OpenAI-compatible hosts report
    ``prompt_tokens_details.cached_tokens``, the Responses API
    ``input_tokens_details.cached_tokens``, DeepSeek ``prompt_cache_hit_tokens``,
    Moonshot a top-level ``cached_tokens``, and Gemini ``cachedContentTokenCount``.
    All of them count those tokens inside the prompt total. Hosts that relay
    Anthropic report writes as ``prompt_tokens_details.cache_write_tokens``.

    Args:
        raw: A provider usage object.

    Returns:
        A (cache read, cache write) pair of token counts, zero when unreported.

    Examples:
        >>> cached_prompt_tokens_of({"prompt_tokens_details": {"cached_tokens": 64}})
        (64, 0)
    """
    if not raw:
        return 0, 0
    read = 0
    write = 0
    for key in ("prompt_tokens_details", "input_tokens_details"):
        details = raw.get(key)
        if isinstance(details, Mapping):
            read = read or _count(details.get("cached_tokens"))
            write = write or _count(details.get("cache_write_tokens"))
    for key in ("prompt_cache_hit_tokens", "cached_tokens", "cachedContentTokenCount"):
        read = read or _count(raw.get(key))
    return read, write


def _count(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return 0
    return value


def reasoning_tokens_of(raw: Mapping[str, Any] | None) -> int | None:
    """The reasoning-token count a provider reported.

    OpenAI Chat Completions uses ``completion_tokens_details.reasoning_tokens`` and
    the Responses API uses ``output_tokens_details.reasoning_tokens``. Gemini reports
    ``thoughtsTokenCount``. A host may also send ``reasoning_tokens`` directly.

    Args:
        raw: A provider usage object.

    Returns:
        The count, or ``None`` when the provider reported none.
    """
    if not raw:
        return None
    for key in ("completion_tokens_details", "output_tokens_details"):
        details = raw.get(key)
        if isinstance(details, Mapping):
            count = _reasoning_count(details.get("reasoning_tokens"))
            if count is not None:
                return count
    for key in ("reasoning_tokens", "thoughtsTokenCount"):
        count = _reasoning_count(raw.get(key))
        if count is not None:
            return count
    return None


def _reasoning_count(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


class Choice(BaseModel):
    """A single completion choice.

    Attributes:
        index: Choice index.
        message: The assistant message.
        finish_reason: Why generation stopped.
    """

    index: int = 0
    message: Message
    finish_reason: FinishReason | str | None = None


class FileRecord(BaseModel):
    """How one file part of a request reached the host.

    Attributes:
        name: The file's name, when it had one.
        media_type: The file's MIME type.
        kind: What :mod:`plural.files` read it as, such as ``"pdf"`` or
            ``"xlsx"``.
        handling: ``"native"`` when the host read the file as sent,
            ``"converted"`` when it received text converted from it.
        sha256: Hex SHA-256 of the original bytes.
        bytes: Size of the original bytes.
        converted_sha256: Hex SHA-256 of the converted text, UTF-8 encoded.
        converter: The converter and its version, such as ``"plural.files/1"``.
        pages: Pages, sheets, or slides read, when the format has them.
    """

    name: str | None = None
    media_type: str
    kind: str
    handling: Literal["native", "converted"]
    sha256: str
    bytes: int
    converted_sha256: str | None = None
    converter: str | None = None
    pages: int | None = None


class ChatResponse(BaseModel):
    """A normalized chat completion response.

    Attributes:
        id: Provider-assigned completion id.
        model: Model that produced the response (may differ from the request).
        choices: Completion choices.
        usage: Token usage and optional cost.
        provider: Provider slug that served the request.
        region: Region of the host that served it. The same provider charges
            different rates per region, so billing needs both.
        created: Unix timestamp when the completion was created.
        raw: Original provider payload for debugging.
        latency_ms: End-to-end latency in milliseconds.
        attempts: Number of attempts (including retries/fallbacks) used.
        files: How each file part of the request reached the host.

    Examples:
        >>> resp = ChatResponse(
        ...     id="chatcmpl-1",
        ...     model="openai/gpt-4o-mini",
        ...     choices=[Choice(message=Message(role="assistant", content="Hi"))],
        ... )
        >>> resp.text
        'Hi'
    """

    id: str
    model: str
    choices: list[Choice]
    usage: Usage = Field(default_factory=Usage)
    provider: str | None = None
    region: str | None = None
    created: int | None = None
    raw: dict[str, Any] | None = None
    latency_ms: float | None = None
    attempts: int = 1
    files: list[FileRecord] = Field(default_factory=list)

    @property
    def message(self) -> Message:
        """First choice's assistant message.

        Returns:
            The assistant :class:`Message` from choice 0.

        Raises:
            IndexError: If there are no choices.
        """
        return self.choices[0].message

    @property
    def text(self) -> str | None:
        """First choice's text content when it is a string.

        Returns:
            The text content, or ``None`` if missing or multipart.
        """
        content = self.message.content
        if isinstance(content, str):
            return content
        return None


class StreamDelta(BaseModel):
    """A partial delta within a stream chunk.

    Attributes:
        role: Role, typically present only on the first delta.
        content: Incremental text content.
        reasoning: Incremental reasoning ("thinking") text. Thinking models emit
            this for seconds before any ``content`` appears, so a client that
            ignores it looks frozen.
        reasoning_started: ``True`` when a thinking block opens. Some hosts
            encrypt the tokens and send empty ``thinking_delta`` events; this
            flag is how a UI learns the model is thinking anyway.
        reasoning_finished: ``True`` when that thinking block closes.
        reasoning_signature: Incremental attestation for the reasoning block.
        tool_calls: Incremental tool call fragments, in OpenAI's streaming shape
            (``index``, ``id``, ``function.name``, ``function.arguments``).
    """

    role: str | None = None
    content: str | None = None
    reasoning: str | None = None
    reasoning_started: bool | None = None
    reasoning_finished: bool | None = None
    reasoning_signature: str | None = None
    tool_calls: list[dict[str, Any]] | None = None


class StreamChunk(BaseModel):
    """A single streaming chunk.

    Attributes:
        id: Completion id.
        model: Model id.
        delta: Incremental content.
        finish_reason: Present on the final chunk when known.
        usage: Usage, typically only on the final chunk.
        provider: Provider slug.
        region: Region of the host serving the stream.
        raw: Original provider chunk payload.
        files: How each file part of the request reached the host; set on
            the first chunk only.
    """

    id: str
    model: str
    delta: StreamDelta = Field(default_factory=StreamDelta)
    finish_reason: FinishReason | str | None = None
    usage: Usage | None = None
    provider: str | None = None
    region: str | None = None
    raw: dict[str, Any] | None = None
    files: list[FileRecord] | None = None

    def to_openai(self) -> dict[str, Any]:
        """Serialize this chunk as an OpenAI Chat Completions SSE object.

        Every adapter yields :class:`StreamChunk`. Hosted gateways and HTTP
        clients that speak the OpenAI wire format must call this rather than
        forwarding :attr:`raw`, which is the provider-native event and is not
        a stable client contract.

        Returns:
            A ``chat.completion.chunk`` object. ``usage`` is present only when
            the host reported it, typically on the last chunk.
        """
        finish = self.finish_reason
        if isinstance(finish, FinishReason):
            finish = finish.value
        payload: dict[str, Any] = {
            "id": self.id,
            "object": "chat.completion.chunk",
            "model": self.model,
            "choices": [
                {
                    "index": 0,
                    "delta": self.delta.model_dump(mode="json", exclude_none=True),
                    "finish_reason": finish,
                }
            ],
        }
        if self.usage is not None:
            payload["usage"] = {
                "prompt_tokens": self.usage.prompt_tokens,
                "completion_tokens": self.usage.completion_tokens,
                "total_tokens": self.usage.total_tokens,
            }
        if self.provider:
            payload["provider"] = self.provider
        if self.region:
            payload["region"] = self.region
        return payload


def text_content(message: Message) -> str:
    """Extract plain text from a message.

    Args:
        message: The message to extract text from.

    Returns:
        Concatenated text content, or an empty string.
    """
    if message.content is None:
        return ""
    if isinstance(message.content, str):
        return message.content
    parts: list[str] = []
    for part in message.content:
        if isinstance(part, TextContent):
            parts.append(part.text)
    return "".join(parts)


def image_parts(message: Message) -> list[ImageContent]:
    """The image parts of a message, in order.

    Args:
        message: The message to read.

    Returns:
        Its image parts; empty for plain text.
    """
    if not isinstance(message.content, list):
        return []
    return [part for part in message.content if isinstance(part, ImageContent)]


def file_parts(message: Message) -> list[FileContent]:
    """The file parts of a message, in order.

    Args:
        message: The message to read.

    Returns:
        Its file parts; empty for plain text.
    """
    if not isinstance(message.content, list):
        return []
    return [part for part in message.content if isinstance(part, FileContent)]
