"""
Prompt Manager supporting versioned prompt templates and structural trust separation.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional
from ..schemas import ReasoningRequest
from ..security import redact_sensitive_text

_VALID_VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")

_TRUSTED_TAG_RE = re.compile(
    r"<\s*/?\s*(?:trusted|untrusted)(?:_[a-zA-Z0-9_.:-]*)?[^>]*>",
    re.IGNORECASE | re.DOTALL,
)
_UNCLOSED_TRUSTED_TAG_RE = re.compile(
    r"<\s*/?\s*(?:trusted|untrusted)(?:_[a-zA-Z0-9_.:-]*)?",
    re.IGNORECASE,
)
_ROLE_TAG_RE = re.compile(
    r"<\s*/?\s*(?:system|developer|assistant|user|instructions?|prompt)(?=\s|/|>|$)[^>]*>",
    re.IGNORECASE | re.DOTALL,
)
_UNCLOSED_ROLE_TAG_RE = re.compile(
    r"<\s*/?\s*(?:system|developer|assistant|user|instructions?|prompt)\b",
    re.IGNORECASE,
)


@dataclass
class RenderedPrompt:
    """Represents a rendered prompt ready for logging, auditing, or LLM inference."""
    version: str
    system_instruction: str
    untrusted_payload: str
    full_prompt: str


class PromptManager:
    """
    Manages versioned prompts and guarantees structural isolation
    between trusted system directives and untrusted user/retrieved inputs.
    """

    def __init__(self, prompts_root: Optional[Path] = None):
        if prompts_root is None:
            self.prompts_root = Path(__file__).parent
        else:
            self.prompts_root = Path(prompts_root)

    def list_available_versions(self) -> List[str]:
        """Lists all discovered prompt template versions."""
        versions = []
        if self.prompts_root.exists():
            for child in self.prompts_root.iterdir():
                if (
                    child.is_dir()
                    and _VALID_VERSION_RE.fullmatch(child.name)
                    and ".." not in child.name
                    and (child / "template.json").is_file()
                    and (child / "system_prompt.txt").is_file()
                ):
                    versions.append(child.name)
        return sorted(versions)

    def _resolve_version_dir(self, version: str) -> Path:
        """Validates a prompt version identifier and resolves its directory safely."""
        if not isinstance(version, str) or not version.strip():
            raise ValueError("Prompt version must be a non-empty string.")
        if ".." in version or not _VALID_VERSION_RE.fullmatch(version):
            raise ValueError(f"Invalid prompt version identifier: {version!r}.")

        root = self.prompts_root.resolve()
        version_dir = (root / version).resolve()
        if version_dir.parent != root:
            raise ValueError(f"Invalid prompt version path traversal attempt: {version!r}.")
        if not version_dir.is_dir():
            available = self.list_available_versions()
            raise FileNotFoundError(
                f"Unsupported prompt version '{version}'. Available versions: {available}."
            )
        return version_dir

    def get_template_metadata(self, version: str) -> Dict[str, Any]:
        """Loads and verifies metadata dictionary for a specified prompt version."""
        version_dir = self._resolve_version_dir(version)
        template_file = version_dir / "template.json"
        if not template_file.is_file():
            raise FileNotFoundError(f"Prompt template version '{version}' not found at {template_file}.")
        with open(template_file, "r", encoding="utf-8") as f:
            metadata = json.load(f)
        if not isinstance(metadata, dict):
            raise ValueError(f"Prompt template metadata for version '{version}' must be a JSON object.")
        meta_version = metadata.get("version")
        if meta_version != version:
            raise ValueError(
                f"Prompt template metadata version mismatch: requested '{version}', "
                f"found {meta_version!r} in {template_file}."
            )
        return metadata

    def get_system_prompt(self, version: str) -> str:
        """Loads trusted system prompt instructions for a given version."""
        version_dir = self._resolve_version_dir(version)
        sys_file = version_dir / "system_prompt.txt"
        if not sys_file.is_file():
            raise FileNotFoundError(f"System prompt file for version '{version}' not found at {sys_file}.")
        content = sys_file.read_text(encoding="utf-8").strip()
        if not content:
            raise ValueError(f"System prompt file for version '{version}' is empty: {sys_file}.")
        return content

    @staticmethod
    def _escape_angle_brackets(match: re.Match[str]) -> str:
        return match.group(0).replace("<", "&lt;").replace(">", "&gt;")

    def _sanitize_untrusted_text(self, text: str) -> str:
        """
        Redacts sensitive data (emails, tokens, passwords, API keys) and escapes
        XML-like delimiter tokens, role tags, comments, and CDATA markers in untrusted
        input before prompt construction.
        """
        if not isinstance(text, str):
            raise TypeError(f"Untrusted text must be a str, got {type(text).__name__}.")

        # Redact sensitive values before constructing prompts
        sanitized, _ = redact_sensitive_text(text)

        # Neutralize XML comments and CDATA wrappers
        sanitized = sanitized.replace("<!--", "&lt;!--").replace("-->", "--&gt;")
        sanitized = sanitized.replace("<![CDATA[", "&lt;![CDATA[").replace("]]>", "]]&gt;")

        # Escape closed and unclosed trusted_*/untrusted_* delimiter tags (case/whitespace/attr-insensitive)
        sanitized = _TRUSTED_TAG_RE.sub(self._escape_angle_brackets, sanitized)
        sanitized = _UNCLOSED_TRUSTED_TAG_RE.sub(self._escape_angle_brackets, sanitized)

        # Escape role/instruction XML tags that could mimic control boundaries
        sanitized = _ROLE_TAG_RE.sub(self._escape_angle_brackets, sanitized)
        sanitized = _UNCLOSED_ROLE_TAG_RE.sub(self._escape_angle_brackets, sanitized)
        return sanitized

    def render_prompt(self, request: ReasoningRequest) -> RenderedPrompt:
        """
        Renders a versioned prompt enforcing structural separation between trusted instructions
        and untrusted user / retrieved context.

        Raises:
            ValueError: If prompt_version is empty/malformed or metadata version mismatches.
            FileNotFoundError: If prompt_version does not exist under prompts_root.
        """
        version = request.prompt_version
        metadata = self.get_template_metadata(version)
        system_instruction = self.get_system_prompt(version)

        # Assemble untrusted blocks with distinct, unambiguous boundary tags
        blocks: List[str] = []

        # 1. Untrusted user query block
        sanitized_query = self._sanitize_untrusted_text(request.user_query)
        blocks.append(
            f"<untrusted_student_query>\n{sanitized_query}\n</untrusted_student_query>"
        )

        # 2. Untrusted screen context block (if provided)
        if request.screen_context:
            sc = request.screen_context
            screen_info = [
                f"frame_id: {sc.frame_id or 'none'}",
                f"window: {sc.active_window_title or 'unknown'}",
                f"ocr_text: {sc.ocr_extracted_text or 'none'}",
                f"synthetic: {sc.synthetic}",
            ]
            sanitized_screen = self._sanitize_untrusted_text("\n".join(screen_info))
            blocks.append(
                f"<untrusted_screen_context>\n{sanitized_screen}\n</untrusted_screen_context>"
            )

        # 3. Untrusted retrieved context items (dialogue history, profile)
        if request.context_items:
            items_str = []
            for item in request.context_items:
                clean_category = self._sanitize_untrusted_text(item.category)
                clean_item_id = self._sanitize_untrusted_text(item.item_id)
                clean_content = self._sanitize_untrusted_text(item.content)
                items_str.append(f"[{clean_category}] (id: {clean_item_id}): {clean_content}")
            blocks.append(
                "<untrusted_retrieved_context>\n" + "\n".join(items_str) + "\n</untrusted_retrieved_context>"
            )

        # 4. Untrusted grounded source references (textbook, slides, code)
        if request.source_references:
            refs_str = []
            for ref in request.source_references:
                clean_source_id = self._sanitize_untrusted_text(ref.source_id)
                clean_source_type = self._sanitize_untrusted_text(ref.source_type)
                clean_title = self._sanitize_untrusted_text(ref.title)
                clean_snippet = self._sanitize_untrusted_text(ref.snippet)
                refs_str.append(
                    f"[source_id: {clean_source_id}] (Type: {clean_source_type}, Title: {clean_title})\n"
                    f"Snippet: {clean_snippet}"
                )
            blocks.append(
                "<untrusted_source_references>\n" + "\n\n".join(refs_str) + "\n</untrusted_source_references>"
            )

        untrusted_payload = "\n\n".join(blocks)

        full_prompt = (
            f"<trusted_system_instruction>\n{system_instruction}\n</trusted_system_instruction>\n\n"
            f"{untrusted_payload}"
        )

        return RenderedPrompt(
            version=metadata["version"],
            system_instruction=system_instruction,
            untrusted_payload=untrusted_payload,
            full_prompt=full_prompt,
        )
