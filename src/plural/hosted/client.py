"""The Plural client.

``Client(api_key=...)`` talks to the hosted gateway and the hosted API.
``Client(providers={...})`` calls providers directly with your own keys. Same
request types and same traces.

Examples:
    >>> from plural.hosted import Client
    >>> Client.__name__
    'Client'
"""

from __future__ import annotations

import copy
import json
import os
import threading
from collections.abc import AsyncIterator, Callable, Iterator, Mapping, Sequence
from contextlib import ExitStack
from pathlib import Path
from typing import Any, cast

import httpx

from plural.catalog.models import ModelCatalog
from plural.config import DEFAULT_SETTINGS, resolve_gateway_url
from plural.errors import (
    AuthenticationError,
    ConfigurationError,
    InvalidRequestError,
    NotFoundError,
)
from plural.hosted.api import (
    AccountsAPI,
    AgentsAPI,
    BenchmarksAPI,
    BlobsAPI,
    CredentialsAPI,
    EnvironmentsAPI,
    HarnessesAPI,
    JobsAPI,
    JsonObject,
    ModelsAPI,
    PackagesAPI,
    ProjectsAPI,
    ReviewsAPI,
    RuntimesAPI,
    SecretsAPI,
    TasksAPI,
    TracesAPI,
    TrialsAPI,
    VerifiersAPI,
    api_root_for,
    push_object,
    raise_http,
)
from plural.providers.anthropic import AnthropicProvider
from plural.providers.azure import AzureOpenAIProvider
from plural.providers.base import Provider, map_transport_error
from plural.providers.bedrock import BedrockProvider
from plural.providers.google import GoogleProvider
from plural.providers.openai_compatible import (
    BasetenProvider,
    DeepSeekProvider,
    FireworksProvider,
    GroqProvider,
    MetaProvider,
    MistralProvider,
    MoonshotProvider,
    OpenAICompatible,
    OpenAIProvider,
    QwenProvider,
    TogetherProvider,
    XAIProvider,
    ZhipuProvider,
)
from plural.routing.policies import RoutingPolicy
from plural.routing.router import AttemptRecord, Router
from plural.tracing.redaction import Redactor, Sampler
from plural.tracing.schema import Attempt, Trace, TraceContext
from plural.tracing.sinks import JSONLSink, Sink
from plural.tracing.writer import TraceWriter
from plural.types import ChatRequest, ChatResponse, Message, StreamChunk, Tool

_PROVIDER_CTORS: dict[str, type] = {
    "openai": OpenAIProvider,
    "anthropic": AnthropicProvider,
    "google": GoogleProvider,
    "groq": GroqProvider,
    "together": TogetherProvider,
    "fireworks": FireworksProvider,
    "baseten": BasetenProvider,
    "xai": XAIProvider,
    "deepseek": DeepSeekProvider,
    "mistral": MistralProvider,
    "meta": MetaProvider,
    "moonshot": MoonshotProvider,
    "qwen": QwenProvider,
    "zhipu": ZhipuProvider,
}

PROVIDER_ENV_KEYS: dict[str, str] = {
    "openai": "OPENAI_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY",
    "google": "GOOGLE_API_KEY",
    "groq": "GROQ_API_KEY",
    "together": "TOGETHER_API_KEY",
    "fireworks": "FIREWORKS_API_KEY",
    "baseten": "BASETEN_API_KEY",
    "xai": "XAI_API_KEY",
    "deepseek": "DEEPSEEK_API_KEY",
    "mistral": "MISTRAL_API_KEY",
    "meta": "META_API_KEY",
    "moonshot": "MOONSHOT_API_KEY",
    "qwen": "DASHSCOPE_API_KEY",
    "zhipu": "ZAI_API_KEY",
    "azure": "AZURE_OPENAI_API_KEY",
    "bedrock": "AWS_BEARER_TOKEN_BEDROCK",
}


def _json_env(name: str) -> dict[str, str]:
    """Read a JSON object from the environment.

    Args:
        name: Environment variable holding a JSON object.

    Returns:
        The decoded mapping, empty when unset or malformed.
    """
    raw = os.environ.get(name)
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    if not isinstance(parsed, dict):
        return {}
    return {str(key): str(value) for key, value in parsed.items()}


def build_azure(api_key: str) -> Provider:
    """Construct an Azure provider from environment configuration.

    Deployment names are chosen by whoever provisions the resource, so they cannot
    be derived from a model id and must be supplied.

    Args:
        api_key: Azure API key.

    Returns:
        A configured Azure provider.
    """
    return AzureOpenAIProvider(
        api_key,
        endpoint=os.environ.get("AZURE_OPENAI_ENDPOINT"),
        deployments=_json_env("AZURE_OPENAI_DEPLOYMENTS"),
        api_version=os.environ.get("AZURE_OPENAI_API_VERSION") or None,
        region=os.environ.get("AZURE_OPENAI_REGION") or "us",
    )


def build_bedrock(api_key: str | None) -> Provider:
    """Construct a Bedrock provider from environment configuration.

    Args:
        api_key: Bedrock API key, or ``None`` to sign with IAM credentials.

    Returns:
        A configured Bedrock provider.
    """
    return BedrockProvider(
        api_key,
        region=(
            os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION") or "us-east-1"
        ),
        models=_json_env("BEDROCK_MODEL_IDS"),
        access_key_id=os.environ.get("AWS_ACCESS_KEY_ID"),
        secret_access_key=os.environ.get("AWS_SECRET_ACCESS_KEY"),
        session_token=os.environ.get("AWS_SESSION_TOKEN"),
    )


_PROVIDER_BUILDERS: dict[str, Any] = {
    "azure": build_azure,
    "bedrock": build_bedrock,
}


def build_provider(slug: str, api_key: str) -> Provider:
    """Build a provider adapter from a slug and key.

    Args:
        slug: Provider slug.
        api_key: Provider API key.

    Returns:
        A configured provider.

    Raises:
        ConfigurationError: If the slug has no adapter.
    """
    builder = _PROVIDER_BUILDERS.get(slug)
    if builder is not None:
        provider: Provider = builder(api_key)
        return provider
    ctor = _PROVIDER_CTORS.get(slug)
    if ctor is None:
        raise ConfigurationError(f"no adapter for provider '{slug}'", provider=slug)
    built: Provider = ctor(api_key)
    return built


class Client:
    """The Plural client: models through the gateway, and the hosted API.

    One credential reaches both. ``chat`` and ``stream`` call models through the
    hosted gateway, or straight to providers with your own keys; the resource
    attributes (``environments``, ``tasks``, ``jobs``, ``trials`` and the rest)
    call the hosted API for one account and, optionally, one project.

    Args:
        api_key: A Plural API key or signed-in access token. Without it, and
            without ``providers``, reads ``PLURAL_API_KEY`` and then the
            ``plural auth login`` session.
        providers: Mapping of provider slug to API key string or Provider
            instance, to call providers directly with your own keys.
        base_url: Gateway base URL. The hosted API root is derived from it.
        project: Project id sent as ``X-Project-Id``; needed when ``api_key``
            is account-scoped. Project-scoped keys already know their project.
            Also reads ``PLURAL_PROJECT``.
        account: Account id sent as ``X-Account-Id`` to act for an
            organization. The server still applies the user's permissions.
        catalog: Optional model catalog.
        policy: Optional routing policy.
        sink: Trace sink. Defaults to ``.plural/traces.jsonl``.
        redactor: Optional redactor applied before persistence.
        sampler: Optional sampler.
        capture_content: Whether to keep full prompt/response content in traces.
        max_retries: Retries per route.
        max_cost_usd: Optional per-request budget.
        default_headers: Extra headers for the gateway client.
        tags: Default tags applied to every trace.
        trace_dir: Directory for the default trace sink.

    Examples:
        Hosted gateway (reads ``PLURAL_API_KEY``)::

            client = Client()

        Bring-your-own upstream keys::

            client = Client(providers={"openai": "sk-..."})

        Account key (project required)::

            client = Client(api_key="plural_...", project="<project_id>")
            client.push(Environment(name="refund-support"))
    """

    def __init__(
        self,
        *,
        api_key: str | None = None,
        providers: Mapping[str, str | Provider] | None = None,
        base_url: str | None = None,
        project: str | None = None,
        account: str | None = None,
        catalog: ModelCatalog | None = None,
        policy: RoutingPolicy | None = None,
        sink: Sink | None = None,
        redactor: Redactor | None = None,
        sampler: Sampler | None = None,
        capture_content: bool | None = None,
        max_retries: int = 2,
        max_cost_usd: float | None = None,
        default_headers: dict[str, str] | None = None,
        tags: dict[str, str] | None = None,
        trace_dir: str | Path | None = None,
    ) -> None:
        if api_key is None and providers is None:
            api_key = os.environ.get("PLURAL_API_KEY")
            if not api_key:
                try:
                    from plural.auth import resolve_session

                    api_key = resolve_session().api_key
                except (OSError, ValueError):
                    api_key = None
        self._setup(
            api_key=api_key,
            base_url=base_url,
            project=project or os.environ.get("PLURAL_PROJECT"),
            account=account,
        )
        self.catalog = catalog or ModelCatalog()
        self.tags = tags or {}
        self.capture_content = (
            DEFAULT_SETTINGS.capture_content if capture_content is None else capture_content
        )
        self._provider_args: dict[str, Any] = {
            "providers": providers,
            "base_url": base_url,
            "default_headers": default_headers,
        }
        self._router_args: dict[str, Any] = {
            "policy": policy,
            "max_retries": max_retries,
            "max_cost_usd": max_cost_usd,
        }
        self._trace_args: dict[str, Any] = {
            "sink": sink,
            "redactor": redactor,
            "sampler": sampler,
            "trace_dir": trace_dir,
        }

    @classmethod
    def connect(
        cls,
        *,
        api_url: str,
        api_key: str | None,
        project: str | None = None,
        account: str | None = None,
        refresh: Callable[[], str | None] | None = None,
        http: httpx.Client | None = None,
    ) -> Client:
        """A client for exactly this credential, reading nothing from the environment.

        Args:
            api_url: The Plural server, as in ``PLURAL_API_URL``. The gateway is
                its ``/v1`` and the hosted API its ``/api/v1``.
            api_key: A Plural API key or signed-in access token.
            project: Project id, or ``None`` to address the account only.
            account: Account id to act for.
            refresh: Called once after a 401 to obtain a fresh access token.
            http: HTTP client, injectable for tests. Without one, the client
                opens its own on first use and keeps its connections alive.

        Returns:
            The client.
        """
        return cls._bare(
            api_key=api_key,
            base_url=resolve_gateway_url(None, {"PLURAL_API_URL": api_url}),
            project=project,
            account=account,
            refresh=refresh,
            http=http,
        )

    def with_project(self, project: str | None) -> Client:
        """The same credential, account and connections, addressed to another project.

        Args:
            project: Project id, or ``None`` to address the account only.

        Returns:
            The client.
        """
        self._http_client()
        clone = copy.copy(self)
        clone.project = project
        clone._bind_resources()
        return clone

    @classmethod
    def _bare(
        cls,
        *,
        api_key: str | None,
        base_url: str | None,
        project: str | None,
        account: str | None,
        refresh: Callable[[], str | None] | None = None,
        http: httpx.Client | None = None,
    ) -> Client:
        client = cls.__new__(cls)
        client._setup(
            api_key=api_key,
            base_url=base_url,
            project=project,
            account=account,
            refresh=refresh,
            http=http,
        )
        client.catalog = ModelCatalog()
        client.tags = {}
        client.capture_content = DEFAULT_SETTINGS.capture_content
        client._provider_args = {"providers": None, "base_url": base_url, "default_headers": None}
        client._router_args = {"policy": None, "max_retries": 2, "max_cost_usd": None}
        client._trace_args = {"sink": None, "redactor": None, "sampler": None, "trace_dir": None}
        return client

    def _setup(
        self,
        *,
        api_key: str | None,
        base_url: str | None,
        project: str | None,
        account: str | None,
        refresh: Callable[[], str | None] | None = None,
        http: httpx.Client | None = None,
    ) -> None:
        self.api_key = api_key
        self.base_url = resolve_gateway_url(base_url)
        self.api_root = api_root_for(self.base_url)
        self.project = project
        self.account = account
        self._refresh = refresh
        self._http = http
        self._http_lock = threading.Lock()
        self._providers: dict[str, Provider] | None = None
        self._router: Router | None = None
        self._writer: TraceWriter | None = None
        self._bind_resources()

    def _bind_resources(self) -> None:
        self.projects = ProjectsAPI(self)
        self.accounts = AccountsAPI(self)
        self.packages = PackagesAPI(self)
        self.blobs = BlobsAPI(self)
        self.models = ModelsAPI(self)
        self.runtimes = RuntimesAPI(self)
        self.secrets = SecretsAPI(self)
        self.credentials = CredentialsAPI(self)
        self.environments = EnvironmentsAPI(self)
        self.tasks = TasksAPI(self)
        self.verifiers = VerifiersAPI(self)
        self.agents = AgentsAPI(self)
        self.harnesses = HarnessesAPI(self)
        self.benchmarks = BenchmarksAPI(self)
        self.traces = TracesAPI(self)
        self.jobs = JobsAPI(self)
        self.trials = TrialsAPI(self)
        self.reviews = ReviewsAPI(self)

    @property
    def providers(self) -> dict[str, Provider]:
        """The model providers this client calls, built on first use.

        Raises:
            ConfigurationError: When there is no Plural API key and no provider key.
        """
        if self._providers is None:
            built = self._build_providers(api_key=self.api_key, **self._provider_args)
            if not built:
                raise ConfigurationError(
                    "Cannot call models.\n"
                    "No Plural API key or provider map was found.\n"
                    "Run `plural auth login`, export PLURAL_API_KEY, or pass "
                    "Client(api_key=...) / Client(providers={...})."
                )
            self._providers = built
        return self._providers

    @property
    def router(self) -> Router:
        """Routes each model call to a provider, built on first use."""
        if self._router is None:
            self._router = Router(self.providers, catalog=self.catalog, **self._router_args)
        return self._router

    @property
    def writer(self) -> TraceWriter:
        """Records model-call traces, built on first use."""
        if self._writer is None:
            args = self._trace_args
            sink = args["sink"]
            if sink is None:
                directory = (
                    Path(args["trace_dir"]) if args["trace_dir"] else DEFAULT_SETTINGS.trace_dir
                )
                sink = JSONLSink(directory / "traces.jsonl")
            redactor = args["redactor"]
            if redactor is None and not self.capture_content:
                redactor = Redactor(drop_content=True)
            self._writer = TraceWriter(sink, redactor=redactor, sampler=args["sampler"])
        return self._writer

    def is_authenticated(self) -> bool:
        """Return whether configured credentials are accepted.

        Sends a lightweight authenticated request to each HTTP provider.
        In-process providers (no HTTP client) are treated as authenticated.

        Returns:
            ``True`` when every provider accepts the credentials or has no
            HTTP client to probe.

        Raises:
            PluralTimeoutError: If a provider cannot be reached.
            PluralError: If a transport error occurs while probing.
        """
        return all(_provider_is_authenticated(provider) for provider in self.providers.values())

    def push(self, obj: Any, **kwargs: Any) -> dict[str, Any]:
        """Push one immutable revision, creating its parent by slug.

        The revision is usable as soon as it is saved and stays private to
        the project. Pushing identical content again returns the same
        revision. To push a project directory with its dependencies, use
        ``plural <kind> push`` or :func:`plural.project.sync.push`.

        Args:
            obj: Environment, Task, Verifier, Agent, Harness, Benchmark, or Trace.
            **kwargs: Hosted revision ids for graph edges, such as a Task's
                ``environment_revision_id`` and ``verifier_revision_ids``.

        Returns:
            The hosted revision record.
        """
        return push_object(self, obj, **kwargs)

    def request(
        self,
        method: str,
        path: str,
        *,
        json: Any = None,
        params: JsonObject | None = None,
        content: bytes | Path | None = None,
        content_type: str | None = None,
        project: bool = True,
        timeout: float | httpx.Timeout | None = 60,
    ) -> Any:
        """Call the hosted API and return its decoded JSON body.

        Args:
            method: HTTP method.
            path: Path under the API root, such as ``/jobs``.
            json: JSON body.
            params: Query parameters.
            content: Raw body, or a file streamed in chunks.
            content_type: Content type for ``content``.
            project: Whether to send the project header.
            timeout: Request timeout.

        Returns:
            The decoded body, or ``{}`` for an empty response.
        """
        response = self._send(
            method,
            path,
            json=json,
            params=params,
            content=content,
            content_type=content_type,
            project=project,
            timeout=timeout,
        )
        if response.status_code == 204 or not response.content or method == "HEAD":
            return {}
        return response.json()

    def request_bytes(self, method: str, path: str, *, params: JsonObject | None = None) -> bytes:
        """Call the hosted API and return the raw body.

        Args:
            method: HTTP method.
            path: Path under the API root.
            params: Query parameters.

        Returns:
            The response body.
        """
        return self._send(method, path, params=params).content

    def server_version(self) -> JsonObject | None:
        """The Plural the server checks revisions with, and the fields it accepts.

        Returns:
            The server's version record, or ``None`` for a server too old to say.
        """
        try:
            return cast(JsonObject, self.request("GET", "/version", project=False))
        except NotFoundError:
            return None

    def push_batch(
        self, items: Sequence[JsonObject], *, force: bool = False, dry_run: bool = False
    ) -> JsonObject:
        """Save every item's revision in order, or none of them.

        Each item is one :meth:`RevisionResourceAPI.batch_item`. A dependency
        pushed in the same batch is named ``batch:<ref>``.

        Args:
            items: The batch items.
            force: Save even when the server would refuse a stale dependency.
            dry_run: Check the batch without saving it.

        Returns:
            The server's record of the batch.
        """
        return cast(
            JsonObject,
            self.request(
                "POST",
                "/push",
                json={"items": list(items), "force": force, "dry_run": dry_run},
                timeout=300,
            ),
        )

    def watch(self, path: str, *, cursor: int = 0) -> Iterator[JsonObject]:
        """Follow a hosted event stream until the server ends it.

        Args:
            path: Path of the stream under the API root.
            cursor: The first event to read.

        Yields:
            Each event's data.
        """
        headers = {**self._headers(), "Accept": "text/event-stream"}
        url = f"{self.api_root}{path}"
        stream = self._http_client().stream(
            "GET", url, headers=headers, params={"cursor": cursor}, timeout=None
        )
        with stream as response:
            if response.status_code >= 400:
                response.read()
                raise_http(response)
            event = ""
            for line in response.iter_lines():
                if not line:
                    event = ""
                elif line.startswith("event:"):
                    event = line.removeprefix("event:").strip()
                elif line.startswith("data:"):
                    if event == "end":
                        # The stream is complete; the server closes it next.
                        return
                    value = json.loads(line.removeprefix("data:").strip())
                    if isinstance(value, dict):
                        yield value

    def _http_client(self) -> httpx.Client:
        with self._http_lock:
            if self._http is None:
                self._http = httpx.Client()
            return self._http

    def _headers(self, *, project: bool = True) -> dict[str, str]:
        if not self.api_key:
            raise ConfigurationError(
                "Hosted calls need credentials. Run `plural auth login` or set PLURAL_API_KEY."
            )
        headers = {"Authorization": f"Bearer {self.api_key}", "User-Agent": "plural-sdk"}
        if self.account:
            headers["X-Account-Id"] = self.account
        if project and self.project:
            headers["X-Project-Id"] = self.project
        return headers

    def _send(
        self,
        method: str,
        path: str,
        *,
        json: Any = None,
        params: JsonObject | None = None,
        content: bytes | Path | None = None,
        content_type: str | None = None,
        project: bool = True,
        timeout: float | httpx.Timeout | None = 60,
    ) -> httpx.Response:
        if json is not None and content is not None:
            raise InvalidRequestError("hosted request cannot contain JSON and raw content")
        for attempt in range(2):
            headers = self._headers(project=project)
            if content_type:
                headers["Content-Type"] = content_type
            url = f"{self.api_root}{path}"
            with ExitStack() as stack:
                # httpx streams an open file in chunks, with its Content-Length.
                body = (
                    stack.enter_context(content.open("rb"))
                    if isinstance(content, Path)
                    else content
                )
                kwargs: dict[str, Any] = {
                    "headers": headers,
                    "json": json,
                    "params": params,
                    "content": body,
                    "timeout": timeout,
                }
                response = self._http_client().request(method, url, **kwargs)
            if response.status_code == 401 and attempt == 0 and self._refresh is not None:
                token = self._refresh()
                if token:
                    self.api_key = token
                    continue
            if response.status_code >= 400:
                raise_http(response)
            return response
        raise AuthenticationError("hosted credentials were rejected", status_code=401)

    def _build_providers(
        self,
        *,
        api_key: str | None,
        providers: Mapping[str, str | Provider] | None,
        base_url: str | None,
        default_headers: dict[str, str] | None,
    ) -> dict[str, Provider]:
        result: dict[str, Provider] = {}
        if api_key:
            result["plural"] = OpenAICompatible(
                api_key=api_key,
                base_url=resolve_gateway_url(base_url),
                name="plural",
                default_headers=default_headers,
                strip_model_prefix=False,
                forward_files=True,
            )
        if providers:
            for name, value in providers.items():
                if not isinstance(value, str):
                    result[name] = value
                elif name not in _PROVIDER_CTORS and name not in _PROVIDER_BUILDERS:
                    if not base_url:
                        # Defaulting to the gateway URL here would send the key to
                        # the wrong host under a name that looks like a real vendor.
                        raise ConfigurationError(
                            f"no adapter for provider '{name}'; pass base_url to "
                            "treat it as an OpenAI-compatible endpoint",
                            provider=name,
                        )
                    result[name] = OpenAICompatible(api_key=value, base_url=base_url, name=name)
                else:
                    result[name] = build_provider(name, value)
        if not providers and not api_key:
            for slug, env_name in PROVIDER_ENV_KEYS.items():
                key = os.environ.get(env_name)
                if key:
                    result[slug] = build_provider(slug, key)
            # Bedrock also works from ambient IAM credentials with no key at all.
            if "bedrock" not in result and os.environ.get("AWS_ACCESS_KEY_ID"):
                result["bedrock"] = build_bedrock(None)
        return result

    def chat(
        self,
        *,
        model: str,
        messages: Sequence[Message | dict[str, Any]],
        models: list[str] | None = None,
        tools: Sequence[Tool | dict[str, Any]] | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        metadata: dict[str, Any] | None = None,
        tags: dict[str, str] | None = None,
        write_trace: bool = True,
        trace_context: TraceContext | None = None,
        **kwargs: Any,
    ) -> ChatResponse:
        """Create a chat completion.

        Args:
            model: Primary model id (``author/slug``).
            messages: Conversation messages.
            models: Optional fallback model chain.
            tools: Optional tools.
            temperature: Sampling temperature.
            max_tokens: Max tokens to generate.
            metadata: Request metadata stored on the trace.
            tags: Extra trace tags.
            write_trace: Whether to persist this model-call trace.
            trace_context: Optional parent and episode lineage.
            **kwargs: Additional :class:`~plural.types.ChatRequest` fields.

        Returns:
            Normalized :class:`~plural.types.ChatResponse`.
        """
        request = self._make_request(
            model=model,
            messages=messages,
            models=models,
            tools=tools,
            temperature=temperature,
            max_tokens=max_tokens,
            metadata=metadata,
            **kwargs,
        )
        trace = self._call_trace(request, tags=tags, trace_context=trace_context)
        try:
            response, attempts = self.router.chat(request)
            self._record_success(trace, request, response, attempts, write_trace=write_trace)
            response.raw = {
                **(response.raw or {}),
                "plural_trace_id": self._response_trace_id(trace, trace_context),
            }
            return response
        except Exception as exc:
            trace.add_llm(request=request, response=None, error=str(exc))
            if write_trace:
                self.writer.record(trace)
            raise

    async def achat(
        self,
        *,
        model: str,
        messages: Sequence[Message | dict[str, Any]],
        models: list[str] | None = None,
        tools: Sequence[Tool | dict[str, Any]] | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        metadata: dict[str, Any] | None = None,
        tags: dict[str, str] | None = None,
        write_trace: bool = True,
        trace_context: TraceContext | None = None,
        **kwargs: Any,
    ) -> ChatResponse:
        """Async chat completion.

        Args:
            model: Primary model id.
            messages: Conversation messages.
            models: Optional fallback chain.
            tools: Optional tools.
            temperature: Sampling temperature.
            max_tokens: Max tokens.
            metadata: Request metadata.
            tags: Extra trace tags.
            write_trace: Whether to persist this model-call trace.
            trace_context: Optional parent and episode lineage.
            **kwargs: Additional request fields.

        Returns:
            Normalized chat response.
        """
        request = self._make_request(
            model=model,
            messages=messages,
            models=models,
            tools=tools,
            temperature=temperature,
            max_tokens=max_tokens,
            metadata=metadata,
            **kwargs,
        )
        trace = self._call_trace(request, tags=tags, trace_context=trace_context)
        try:
            response, attempts = await self.router.achat(request)
            self._record_success(trace, request, response, attempts, write_trace=write_trace)
            response.raw = {
                **(response.raw or {}),
                "plural_trace_id": self._response_trace_id(trace, trace_context),
            }
            return response
        except Exception as exc:
            trace.add_llm(request=request, response=None, error=str(exc))
            if write_trace:
                self.writer.record(trace)
            raise

    def stream(
        self,
        *,
        model: str,
        messages: Sequence[Message | dict[str, Any]],
        models: list[str] | None = None,
        tags: dict[str, str] | None = None,
        write_trace: bool = True,
        trace_context: TraceContext | None = None,
        **kwargs: Any,
    ) -> Iterator[StreamChunk]:
        """Stream a chat completion and record a trace on completion.

        Args:
            model: Primary model id.
            messages: Conversation messages.
            models: Optional fallback chain.
            tags: Extra trace tags.
            write_trace: Whether to persist this model-call trace.
            trace_context: Optional parent and episode lineage.
            **kwargs: Additional request fields.

        Yields:
            Stream chunks.
        """
        request = self._make_request(
            model=model, messages=messages, models=models, stream=True, **kwargs
        )
        trace = self._call_trace(request, tags=tags, trace_context=trace_context)
        response_trace_id = self._response_trace_id(trace, trace_context)

        def on_complete(response: ChatResponse, attempts: list[AttemptRecord]) -> None:
            self._record_success(
                trace,
                request,
                response,
                attempts,
                write_trace=write_trace,
            )

        for chunk in self.router.stream(request, on_complete=on_complete):
            yield chunk.model_copy(
                update={
                    "raw": {
                        **(chunk.raw or {}),
                        "plural_trace_id": response_trace_id,
                    }
                }
            )

    async def astream(
        self,
        *,
        model: str,
        messages: Sequence[Message | dict[str, Any]],
        models: list[str] | None = None,
        tags: dict[str, str] | None = None,
        write_trace: bool = True,
        trace_context: TraceContext | None = None,
        **kwargs: Any,
    ) -> AsyncIterator[StreamChunk]:
        """Async streaming chat completion.

        Args:
            model: Primary model id.
            messages: Conversation messages.
            models: Optional fallback chain.
            tags: Extra trace tags.
            write_trace: Whether to persist this model-call trace.
            trace_context: Optional parent and episode lineage.
            **kwargs: Additional request fields.

        Yields:
            Stream chunks.
        """
        request = self._make_request(
            model=model, messages=messages, models=models, stream=True, **kwargs
        )
        trace = self._call_trace(request, tags=tags, trace_context=trace_context)
        response_trace_id = self._response_trace_id(trace, trace_context)

        def on_complete(response: ChatResponse, attempts: list[AttemptRecord]) -> None:
            self._record_success(
                trace,
                request,
                response,
                attempts,
                write_trace=write_trace,
            )

        async for chunk in self.router.astream(request, on_complete=on_complete):
            yield chunk.model_copy(
                update={
                    "raw": {
                        **(chunk.raw or {}),
                        "plural_trace_id": response_trace_id,
                    }
                }
            )

    def label(
        self,
        trace_id: str,
        *,
        scores: dict[str, float] | None = None,
        reward: float | None = None,
        labels: dict[str, Any] | None = None,
        feedback: str | None = None,
    ) -> None:
        """Attach a late outcome label to a trace.

        Args:
            trace_id: Trace id returned via ``response.raw['plural_trace_id']``.
            scores: Named scores.
            reward: Scalar reward.
            labels: Discrete labels.
            feedback: Free-form feedback.
        """
        self.writer.label(
            trace_id,
            scores=scores,
            reward=reward,
            labels=labels,
            feedback=feedback,
        )

    def flush(self) -> None:
        """Flush pending traces."""
        if self._writer is not None:
            self._writer.flush()

    def close(self) -> None:
        """Flush traces and close providers."""
        if self._writer is not None:
            self._writer.close()
        for provider in (self._providers or {}).values():
            provider.close()

    async def aclose(self) -> None:
        """Async close."""
        if self._writer is not None:
            self._writer.close()
        for provider in (self._providers or {}).values():
            await provider.aclose()

    def __enter__(self) -> Client:
        """Enter context manager.

        Returns:
            This client instance.
        """
        return self

    def __exit__(self, *args: object) -> None:
        """Exit context manager and close resources."""
        self.close()

    def _make_request(
        self,
        *,
        model: str,
        messages: Sequence[Message | dict[str, Any]],
        models: list[str] | None = None,
        tools: Sequence[Tool | dict[str, Any]] | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        metadata: dict[str, Any] | None = None,
        stream: bool = False,
        **kwargs: Any,
    ) -> ChatRequest:
        parsed_messages = [
            m if isinstance(m, Message) else Message.model_validate(m) for m in messages
        ]
        parsed_tools = None
        if tools is not None:
            parsed_tools = [t if isinstance(t, Tool) else Tool.model_validate(t) for t in tools]
        return ChatRequest(
            model=model,
            messages=parsed_messages,
            models=models,
            tools=parsed_tools,
            temperature=temperature,
            max_tokens=max_tokens,
            metadata=metadata or {},
            stream=stream,
            **kwargs,
        )

    def _record_success(
        self,
        trace: Trace,
        request: ChatRequest,
        response: ChatResponse,
        attempts: list[AttemptRecord],
        *,
        write_trace: bool = True,
    ) -> None:
        req_for_trace: ChatRequest | dict[str, Any]
        resp_for_trace: ChatResponse | None
        if self.capture_content:
            req_for_trace = request
            resp_for_trace = response
        else:
            req_for_trace = request.model_dump(exclude={"messages"})
            resp_for_trace = response.model_copy(
                update={
                    "choices": [
                        c.model_copy(
                            update={"message": c.message.model_copy(update={"content": None})}
                        )
                        for c in response.choices
                    ]
                }
            )
        trace.add_llm(
            request=req_for_trace,
            response=resp_for_trace,
            attempts=[Attempt(**a.to_dict()) for a in attempts],
        )
        if response.choices:
            trace.stop_reason = response.choices[0].finish_reason
        if write_trace:
            self.writer.record(trace)

    def _call_trace(
        self,
        request: ChatRequest,
        *,
        tags: dict[str, str] | None,
        trace_context: TraceContext | None,
    ) -> Trace:
        return Trace(
            trace_kind="llm_call" if trace_context is not None else "production",
            parent_trace_id=trace_context.parent_trace_id if trace_context else None,
            episode_trace_id=trace_context.episode_trace_id if trace_context else None,
            model=request.model,
            tags={**self.tags, **(tags or {})},
            metadata=dict(request.metadata),
        )

    @staticmethod
    def _response_trace_id(trace: Trace, trace_context: TraceContext | None) -> str:
        if trace_context is not None and trace_context.episode_trace_id:
            return trace_context.episode_trace_id
        return trace.trace_id


def _provider_is_authenticated(provider: Provider) -> bool:
    """Probe one provider and report whether credentials were accepted.

    Args:
        provider: Configured provider adapter.

    Returns:
        ``True`` when the provider accepts the credentials or has no HTTP client.

    Raises:
        PluralError: If a transport error occurs while probing.
    """
    http = getattr(provider, "_client", None)
    if not isinstance(http, httpx.Client):
        return True
    name = getattr(provider, "name", "") or "unknown"
    path, headers = _auth_probe(provider, name)
    try:
        response = http.get(path, headers=headers)
    except Exception as exc:
        raise map_transport_error(exc, provider=name) from exc
    return response.status_code not in {401, 403}


def _auth_probe(provider: Provider, name: str) -> tuple[str, dict[str, str] | None]:
    """Return the path and optional headers for an auth probe.

    Args:
        provider: Configured provider adapter.
        name: Provider slug.

    Returns:
        A ``(path, headers)`` pair. ``headers`` is ``None`` when the provider
        client's default headers already carry credentials.
    """
    if name == "anthropic":
        return "/v1/models", None
    if name == "bedrock":
        path = "/foundation-models"
        signing = getattr(provider, "_signing", None)
        config = getattr(provider, "config", None)
        if signing:
            from plural.providers.bedrock import sigv4_headers

            access_key_id, secret_access_key, session_token = signing
            base_url = getattr(config, "base_url", "") if config is not None else ""
            return path, sigv4_headers(
                method="GET",
                url=f"{base_url}{path}",
                region=getattr(provider, "aws_region", "us-east-1"),
                payload=b"",
                access_key_id=access_key_id,
                secret_access_key=secret_access_key,
                session_token=session_token,
            )
        api_key = getattr(config, "api_key", "") if config is not None else ""
        return path, {"Authorization": f"Bearer {api_key}"}
    return "/models", None
