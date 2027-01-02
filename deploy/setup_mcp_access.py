#!/usr/bin/env python3
"""LearnHouse の MCP を、運用担当者の端末だけに開く。1回だけ実行する。

専用のサービストークンを作って macOS の Keychain に保存し、MCP の宛先だけを許可する Access のアプリを作る。
CLOUDFLARE_API_TOKEN と CLOUDFLARE_ACCOUNT_ID は cf-exec が渡す。秘密の値は引数と出力に出さない。
"""
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request

API = "https://api.cloudflare.com/client/v4"
APP = "LearnHouse MCP"
TOKEN = "learnhouse-mcp"
DURATION = "8760h"
HOST = "learnhouse.image-pit.com"
PATHS = (
    "/mcp",
    "/.well-known/oauth-protected-resource",
    "/.well-known/oauth-authorization-server",
    "/oauth/register",
    "/oauth/token",
)
SECURITY = "/usr/bin/security"
KEYCHAIN = {"client_id": "learnhouse-access-client-id", "client_secret": "learnhouse-access-client-secret"}


class SetupError(Exception):
    """表示してよい文だけを持つ。"""


def call(method, path, body=None):
    request = urllib.request.Request(
        f"{API}/accounts/{os.environ['CLOUDFLARE_ACCOUNT_ID']}/access/{path}",
        data=None if body is None else json.dumps(body).encode(),
        method=method,
        headers={"Authorization": f"Bearer {os.environ['CLOUDFLARE_API_TOKEN']}", "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            answer = json.load(response)
    except urllib.error.HTTPError as error:
        raise SetupError(f"Cloudflareが {method} {path.split('/')[0]} を断りました（HTTP {error.code}）") from None
    except (OSError, ValueError):
        raise SetupError(f"Cloudflareの {method} {path.split('/')[0]} の結果を確認できません") from None
    if not answer.get("success"):
        raise SetupError(f"Cloudflareの {method} {path.split('/')[0]} が失敗しました")
    return answer["result"]


def refuse_existing():
    for kind, name in (("apps", APP), ("service_tokens", TOKEN)):
        page = 1
        while items := call("GET", f"{kind}?per_page=50&page={page}"):
            if any(item.get("name") == name for item in items):
                raise SetupError(f"同じ名前の設定が既にあります: {name}。何も変えていません")
            if len(items) < 50:
                break
            page += 1


def save(token):
    for field, item in KEYCHAIN.items():
        value = token[field]
        # security の対話モードは空白で区切る。区切りや改行を含む値は渡さない。
        if not re.fullmatch(r"[A-Za-z0-9._-]+", value):
            raise SetupError("サービストークンの形式が想定と違います")
        command = f"add-generic-password -U -a learnhouse-mcp -s {item} -w {value}\n"
        result = subprocess.run([SECURITY, "-i"], input=command, capture_output=True, text=True)
        if result.returncode or result.stderr:
            raise SetupError(f"Keychainに保存できません: {item}")


def create_app(token_id):
    app = call("POST", "apps", {
        "name": APP,
        "type": "self_hosted",
        "domain": HOST + PATHS[0],
        "destinations": [{"type": "public", "uri": HOST + path} for path in PATHS],
        "session_duration": "24h",
        "app_launcher_visible": False,
    })
    try:
        # ポリシーを付けるまで、このアプリは誰も通さない。
        call("POST", f"apps/{app['id']}/policies", {
            "name": "MCP service token",
            "decision": "non_identity",
            "precedence": 1,
            "include": [{"service_token": {"token_id": token_id}}],
        })
    except SetupError:
        call("DELETE", f"apps/{app['id']}")
        raise


def main():
    try:
        if not os.environ.get("CLOUDFLARE_API_TOKEN") or not os.environ.get("CLOUDFLARE_ACCOUNT_ID"):
            raise SetupError("cf-exec から実行してください")
        refuse_existing()
        token = call("POST", "service_tokens", {"name": TOKEN, "duration": DURATION})
        try:
            save(token)
            create_app(token["id"])
        except BaseException:
            # 途中で止まったら、使えない鍵を残さない。
            call("DELETE", f"service_tokens/{token['id']}")
            raise
    except SetupError as error:
        print(error, file=sys.stderr)
        return 1
    print(json.dumps({"app": APP, "service_token": TOKEN, "destinations": len(PATHS)}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
