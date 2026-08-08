"""cloud-artifacts 子系统。对应原版 packages/cloud-artifacts/(Cloudflare Worker + R2)+ 客户端。

把 HTML/数据看板上传到公开 URL(7d/30d 过期)。服务端为 Cloudflare Worker(部署在
packages/cloud-artifacts/,端口不实现服务端);客户端经 HTTP POST 上传,无凭证时降级
到本地文件(.claude/artifacts/<id>.html)返回 file:// 路径。

env:CCP_ARTIFACTS_UPLOAD_URL(Worker 地址)+ CCP_ARTIFACTS_API_TOKEN。
"""

from __future__ import annotations

import os
import uuid
from pathlib import Path


def is_artifacts_upload_configured() -> bool:
    return bool(
        os.environ.get("CCP_ARTIFACTS_UPLOAD_URL")
        and os.environ.get("CCP_ARTIFACTS_API_TOKEN")
    )


def upload_artifact(
    html: str,
    *,
    name: str | None = None,
    expiry_days: int = 7,
    cwd: str | None = None,
) -> dict:
    """上传 HTML 看板,返回 {url, expires_in_days, local: bool}。
    无凭证 -> 本地降级(写 .claude/artifacts/<id>.html)。"""
    artifact_id = uuid.uuid4().hex[:12]
    title = name or f"artifact-{artifact_id}"
    if is_artifacts_upload_configured():
        url = _upload_remote(html, artifact_id, title, expiry_days)
        if url is not None:
            return {"url": url, "expires_in_days": expiry_days, "local": False, "id": artifact_id}
    # 本地降级
    path = _write_local(html, artifact_id, title, cwd or os.getcwd())
    return {"url": f"file://{path}", "expires_in_days": expiry_days, "local": True, "id": artifact_id, "path": str(path)}


def _upload_remote(html: str, artifact_id: str, title: str, expiry_days: int) -> str | None:
    """POST 到 Cloudflare Worker,返回公开 URL。失败返回 None。"""
    try:
        import httpx

        endpoint = os.environ["CCP_ARTIFACTS_UPLOAD_URL"]
        token = os.environ["CCP_ARTIFACTS_API_TOKEN"]
        with httpx.Client(timeout=30) as client:
            r = client.post(
                endpoint,
                json={
                    "id": artifact_id,
                    "title": title,
                    "html": html,
                    "expiry_days": expiry_days,
                },
                headers={"Authorization": f"Bearer {token}"},
            )
            r.raise_for_status()
            payload = r.json()
            return payload.get("url")
    except Exception:
        return None


def _write_local(html: str, artifact_id: str, title: str, cwd: str) -> Path:
    """本地降级:写 .claude/artifacts/<id>.html。"""
    d = Path(cwd) / ".claude" / "artifacts"
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"{artifact_id}.html"
    full = f"<!-- artifact: {title} (local fallback) -->\n{html}"
    path.write_text(full, encoding="utf-8")
    return path
