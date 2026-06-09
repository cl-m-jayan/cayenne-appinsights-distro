"""Application Insights 接続テストスクリプト (Distro 版)。

azure-monitor-opentelemetry の configure_azure_monitor() を使って
Cayenne のスパン構造を模した親子スパンを Application Insights に送信し、
接続が正しく動作することを確認する。

Approach 1 (exporter 版) との違い:
    - configure_azure_monitor() が TracerProvider を自動作成・設定する
    - 自動でサンプラー (ApplicationInsightsSampler) が付く
    - HTTP リクエスト等の auto-instrumentation が有効になる

使い方:
    1. .env に APPLICATIONINSIGHTS_CONNECTION_STRING を設定
    2. uv run python test_appinsights.py
    3. Azure Portal で 2〜5 分待ってから確認
"""

import os
import sys
import time

from dotenv import load_dotenv

load_dotenv()

conn_str = os.getenv("APPLICATIONINSIGHTS_CONNECTION_STRING")
if not conn_str:
    print("ERROR: APPLICATIONINSIGHTS_CONNECTION_STRING が .env に設定されていません。")
    print()
    print("Azure Portal で Application Insights リソースを作成し、")
    print("接続文字列を .env ファイルに追加してください:")
    print()
    print('  APPLICATIONINSIGHTS_CONNECTION_STRING="InstrumentationKey=...;IngestionEndpoint=..."')
    sys.exit(1)

try:
    from azure.monitor.opentelemetry import configure_azure_monitor
except ImportError:
    print("ERROR: azure-monitor-opentelemetry がインストールされていません。")
    print("  uv sync を実行してください。")
    sys.exit(1)

configure_azure_monitor(connection_string=conn_str)

from opentelemetry import trace

tracer = trace.get_tracer("cayenne-appinsights-test")

print("テストスパンを生成中 (Distro 版)...")

with tracer.start_as_current_span("workflow TEST-001") as parent:
    parent.set_attribute("gen_ai.operation.name", "workflow")
    parent.set_attribute("gen_ai.input.messages", '{"requirement": "テスト要求", "id": "TEST-001"}')
    parent.set_attribute("gen_ai.output.messages", '{"determination": "satisfied"}')

    with tracer.start_as_current_span("要求分析") as child1:
        child1.set_attribute("gen_ai.operation.name", "要求分析")
        child1.set_attribute("gen_ai.system", "azure.openai")
        child1.set_attribute("gen_ai.request.model", "gpt-4.1")
        child1.set_attribute("gen_ai.input.messages", "テスト用プロンプト: 要求を分析してください")
        child1.set_attribute("gen_ai.output.messages", '{"items": [{"summary": "テスト分析結果"}]}')
        child1.set_attribute("gen_ai.usage.input_tokens", 150)
        child1.set_attribute("gen_ai.usage.output_tokens", 80)
        time.sleep(0.1)

    with tracer.start_as_current_span("プロセス要求分類") as child2:
        child2.set_attribute("gen_ai.operation.name", "プロセス要求分類")
        child2.set_attribute("gen_ai.system", "azure.openai")
        child2.set_attribute("gen_ai.request.model", "gpt-4.1")
        child2.set_attribute("gen_ai.input.messages", "テスト用プロンプト: プロセス要求を分類してください")
        child2.set_attribute("gen_ai.output.messages", '{"process_requirement": "False"}')
        child2.set_attribute("gen_ai.usage.input_tokens", 120)
        child2.set_attribute("gen_ai.usage.output_tokens", 40)
        time.sleep(0.1)

    with tracer.start_as_current_span("適合性判定") as child3:
        child3.set_attribute("gen_ai.operation.name", "適合性判定")
        child3.set_attribute("gen_ai.system", "azure.openai")
        child3.set_attribute("gen_ai.request.model", "gpt-5.4")
        child3.set_attribute("gen_ai.input.messages", "テスト用プロンプト: 適合性を判定してください")
        child3.set_attribute("gen_ai.output.messages", '{"determination": "satisfied", "justification": "テスト判定理由"}')
        child3.set_attribute("gen_ai.usage.input_tokens", 500)
        child3.set_attribute("gen_ai.usage.output_tokens", 200)
        child3.set_attribute("gen_ai.response.model", "gpt-5.4")
        child3.set_attribute("github.copilot.cost", 0.015)
        child3.set_attribute("github.copilot.server_duration", 3200.0)
        time.sleep(0.2)

print("スパン生成完了。フラッシュ中...")
trace.get_tracer_provider().shutdown()
print()
print("送信完了! Azure Portal で以下を確認してください (2〜5 分の遅延あり):")
print()
print("  1. Application Insights → Transaction search")
print("     'workflow TEST-001' が表示されるはずです")
print()
print("  2. Application Insights → Logs で以下の KQL を実行:")
print()
print("     requests")
print('     | where timestamp > ago(30m)')
print('     | where name == "workflow TEST-001"')
print()
print("     dependencies")
print('     | where timestamp > ago(30m)')
print('     | where name in ("要求分析", "プロセス要求分類", "適合性判定")')
print('     | extend model = tostring(customDimensions["gen_ai.request.model"])')
print('     | extend in_tokens = toint(customDimensions["gen_ai.usage.input_tokens"])')
print('     | project timestamp, operation_Id, name, model, in_tokens, duration')
print()
print("  [Distro 版の特徴]")
print("  - configure_azure_monitor() が TracerProvider を自動構成")
print("  - ApplicationInsightsSampler が有効 (サンプリングされる可能性あり)")
print("  - auto-instrumentation が有効 (HTTP 呼び出し等も自動トレース)")
