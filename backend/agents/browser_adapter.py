from __future__ import annotations

import platform
import shutil
from importlib.util import find_spec
from pathlib import Path

from backend.schemas.discovery import (
    BrowserAdapterStatus,
    BrowserHandoff,
    DiscoveryCandidate,
)


class EgoLiteBrowserAdapter:
    """Browser capability boundary; never exposes browser cookies."""

    name = "persistent-chrome"

    def status(self) -> BrowserAdapterStatus:
        command = shutil.which("ego-browser")
        system = platform.system()
        if command:
            return BrowserAdapterStatus(
                name=self.name,
                available=True,
                platform=system,
                command=command,
                reason="已检测到 ego-browser 命令",
                preserves_login_state=True,
            )
        chrome_paths = [
            Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
            Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
        ]
        browser = next((path for path in chrome_paths if path.exists()), None)
        if browser and find_spec("playwright") is not None:
            return BrowserAdapterStatus(
                name=self.name,
                available=True,
                platform=system,
                command=str(browser),
                reason="已检测到 Playwright 与本机 Chrome/Edge，可使用独立持久登录会话",
                preserves_login_state=True,
            )
        reason = (
            "未检测到可用的 ego-browser，且 Playwright 或 Chrome/Edge 未安装"
        )
        return BrowserAdapterStatus(
            name=self.name,
            available=False,
            platform=system,
            command=None,
            reason=reason,
            preserves_login_state=False,
        )

    def handoff(
        self, candidate: DiscoveryCandidate
    ) -> BrowserHandoff:
        adapter = self.status()
        instructions = [
            "在可见浏览器中打开论文落地页",
            "用户本人完成登录、机构认证、验证码或二次验证",
            "确认账号或机构订阅允许下载该论文",
            "下载前再次核对题名、DOI、版本和使用目的",
            "将合法下载的 PDF 放入科研智能体的待导入目录",
        ]
        if not adapter.available:
            instructions.insert(
                0,
                "当前不能自动执行；需安装 Playwright 与 Chrome/Edge，"
                "或由用户在普通浏览器中手动完成",
            )
        return BrowserHandoff(
            candidate_id=candidate.id,
            landing_url=candidate.landing_url,
            adapter=adapter,
            requires_user_action=True,
            instructions=instructions,
            prohibited_actions=[
                "绕过付费墙、验证码、机构访问控制或并发限制",
                "向第三方导出 Cookie、密码、Token 或完整浏览器配置",
                "自动使用来源不明的谷歌学术镜像或盗版论文站点",
                "批量下载超出个人授权或站点条款允许的内容",
            ],
        )
