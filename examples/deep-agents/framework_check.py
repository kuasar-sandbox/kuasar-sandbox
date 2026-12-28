"""Deterministic Deep Agents framework tool witness. No real LLM or cloud use."""
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from deepagents import create_deep_agent

class ScriptedOfflineModel(FakeMessagesListChatModel):
    def bind_tools(self, tools, *, tool_choice=None, **kwargs):
        return self

def framework_execute(backend, command, expected):
    model=ScriptedOfflineModel(responses=[
        AIMessage(content="",tool_calls=[{"name":"execute","args":{"command":command,"timeout":15},"id":"kuasar-check"}]),
        AIMessage(content="Offline deterministic test complete.")
    ])
    graph=create_deep_agent(model=model,backend=backend)
    result=graph.invoke({"messages":[HumanMessage(content="Run the fixed demonstration command.")]})
    actual=[m for m in result["messages"] if isinstance(m,ToolMessage) and m.tool_call_id=="kuasar-check"]
    assert len(actual)==1 and actual[0].name=="execute"
    assert actual[0].status=="success", actual[0].content
    assert expected in str(actual[0].content), actual[0].content
    return actual[0].content
