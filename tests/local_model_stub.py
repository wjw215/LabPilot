"""Scripted model replies exclusively for tests."""
import json

def call(name,**args):
    return {"role":"assistant","content":None,"tool_calls":[dict(id="abc",type="function",
            function=dict(name=name,arguments=json.dumps(args)))]}


def scripted(*steps):
    script=iter(steps)
    def model(messages,tools):
        step=next(script)
        if callable(step):
            step=step(messages,tools)
        if isinstance(step,str):
            step={"role":"assistant","content":step}
        return step,dict(prompt_tokens=22,completion_tokens=12)
    return model




def purchase_selected(messages, tools):
    request = json.loads(messages[-1]["content"])
    context=request["context"]
    item=context.get("referenced_product") or context["selected"]
    return call("record_purchase", sku=item["sku"], statement=request["request"])


def batch(*actions):
    calls = [dict(action["tool_calls"][0], id=f"tool-{i}") for i,action in enumerate(actions)]
    return {"role":"assistant","content":None,"tool_calls":calls}
