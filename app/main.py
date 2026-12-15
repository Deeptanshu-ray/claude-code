import argparse
import os
import sys
import subprocess
import json
from urllib.parse import urlparse, unquote
from openai import OpenAI
from pathlib import Path
from collections import defaultdict
from lsp_client import LSPClient

API_KEY = os.getenv("OPENROUTER_API_KEY")
BASE_URL = os.getenv("OPENROUTER_BASE_URL", default="https://openrouter.ai/api/v1")
MODEL = os.getenv("OPENROUTER_MODEL", default="meta/muse-ember-1.1:free")
#Default is what I used. Burnt 1.4M tokens in under 30 minutes!! 
#I suggest using a different model. This one hits rate limit way too often
WORKING_DIR = Path.cwd().resolve()
skills_dir = Path(".claude/skills")
active_dir = None

def format_lsp_result(reply, operation):

    if isinstance(reply, dict) and "result" in reply:
        reply = reply["result"]

    if reply is None:
        return "No results found."

    if isinstance(reply, dict):
        locations = [reply]
    else:
        locations = reply

    if operation == "goToDefinition":

        results = []

        for loc in locations:

            if "targetUri" in loc:
                uri = loc["targetUri"]
                rng = loc.get("targetSelectionRange") or loc["targetRange"]
            else:
                uri = loc["uri"]
                rng = loc["range"]

            parsed = urlparse(uri)
            file_path = unquote(parsed.path) if parsed.scheme == "file" else uri

            filename = Path(file_path).name

            line = rng["start"]["line"] + 1
            character = rng["start"]["character"] + 1

            results.append(f"{filename}:{line}:{character}")

        return "\n".join(results) if results else "No definition found."

    elif operation == "findReferences":

        grouped = defaultdict(list)
        total = 0

        for loc in locations:

            uri = loc["uri"]
            rng = loc["range"]

            parsed = urlparse(uri)
            file_path = unquote(parsed.path) if parsed.scheme == "file" else uri

            filename = Path(file_path).name

            line = rng["start"]["line"] + 1
            character = rng["start"]["character"] + 1

            grouped[filename].append((line, character))
            total += 1

        if total == 0:
            return "No references found."

        output = [
            f"Found {total} references across {len(grouped)} files:"
        ]

        for filename, positions in grouped.items():

            output.append("")
            output.append(f"{filename}:")

            positions.sort()

            for line, character in positions:
                output.append(f"  Line {line}:{character}")

        return "\n".join(output)

    return "Unsupported LSP operation."
    
def path_to_uri(file_path):
    path = Path(file_path).expanduser()

    if not path.is_absolute():
        path = WORKING_DIR / path
    return path.resolve().as_uri()
    
def parse_yaml(content):
    lines = content.splitlines()
    try:
        end = next(
            i for i in range(1, len(lines))
            if lines[i].strip() == "---"
        )
    except StopIteration:
        raise ValueError("Closing frontmatter delimiter not found")
    
    yaml_content = lines[1:end]
    cont=[]
    for line in yaml_content:
        parser=line.split(":")
        parser[1]=parser[1].strip()
        cont.append(parser[1])
    return cont
    
def parse_skill(content,args=None):
    lines = content.splitlines()
    try:
        end = next(
            i for i in range(1, len(lines))
            if lines[i].strip() == "---"
        )
    except StopIteration:
        raise ValueError("Closing frontmatter delimiter not found")
    
    yaml_content = lines[end+1:]
    text="\n".join(yaml_content)
    if args:
        i=0
        while i<len(text):
            if text[i]=="$":
                if text[i+1].isnumeric():
                    text=text[0:i]+args[int(text[i+1])]+text[i+2:]
                    i=i+1
                elif i+13<=len(text) and text[i+1:i+11]=="ARGUMENTS[":
                    text=text[0:i]+args[int(text[i+11])]+text[i+13:]
                    i=i+12
                elif i+10<=len(text) and text[i+1:i+10]=="ARGUMENTS":
                    attach=" ".join(args)
                    text=text[0:i]+attach+text[i+10:]
                    i=i+9
            i+=1
    return text
    
    
def collect_new_diagnostics(lsp_client,dicty):
    if lsp_client is None:
        return None

    cursor = getattr(lsp_client, "notification_cursor", 0)
    batch = lsp_client.notifications(after=cursor, timeout_ms=0)
    lsp_client.notification_cursor = batch["cursor"]
    current_diagnostics = getattr(lsp_client, "current_diagnostics", {})
    shown_diagnostics = getattr(lsp_client, "shown_diagnostics", {})
    updated_uris = set()

    for notification in batch.get("notifications", []):
        if notification.get("method") != "textDocument/publishDiagnostics":
            continue
        params = notification["params"]
        uri = params["uri"]
        version = params.get("version")
        if version is not None and version != dicty.get(uri, [None, None])[1]:
            continue
        current_diagnostics[uri] = params.get("diagnostics", [])
        updated_uris.add(uri)

    lsp_client.current_diagnostics = current_diagnostics
    new_by_uri = {}
    for uri in updated_uris:
        diagnostics = current_diagnostics[uri]
        previously_shown = shown_diagnostics.get(uri, set())
        new_diagnostics = [
            diagnostic
            for diagnostic in diagnostics
            if json.dumps(diagnostic, sort_keys=True) not in previously_shown
        ]
        shown_diagnostics[uri] = {
            json.dumps(diagnostic, sort_keys=True) for diagnostic in diagnostics
        }
        if new_diagnostics:
            new_by_uri[uri] = new_diagnostics
    lsp_client.shown_diagnostics = shown_diagnostics
    if not new_by_uri:
        return None
    sections = []
    for uri, diagnostics in new_by_uri.items():
        path = Path(unquote(urlparse(uri).path)).resolve()
        relative_path = os.path.relpath(path, Path.cwd())
        lines = [f"{relative_path}:"]
        for diagnostic in diagnostics:
            start = diagnostic["range"]["start"]
            lines.append(
                f"  [Line {start['line'] + 1}:{start['character'] + 1}] {diagnostic['message']}"
            )
        sections.append("\n".join(lines))
    return (
        "<new-diagnostics>The following new diagnostic issues were detected:\n\n"
        + "\n\n".join(sections)
        + "</new-diagnostics>"
    )
    
def append_diagnostic_feedback(messages, diagnostic_feedback):
    for message in reversed(messages):
        if message.get("role") == "tool":
            previous_content = message.get("content") or ""
            message["content"] = f"{previous_content}\n\n{diagnostic_feedback}".strip()
            return
    messages.append({"role": "user", "content": diagnostic_feedback})

def subagent(message,client,lsp_client,dicty=None):
    global active_dir
    if dicty is None:
        dicty = {}
    while True:
        diagnostic_feedback = collect_new_diagnostics(lsp_client,dicty)
        if diagnostic_feedback:
            append_diagnostic_feedback(message, diagnostic_feedback)
        chat = client.chat.completions.create(
        model=MODEL,
        messages=message,
        tools=[{"type": "function","function": {"name": "Read","description": "Read and return the contents of a file","parameters": {"type": "object",
      	"properties": {
        	"file_path": {
          	"type": "string",
          	"description": "The path to the file to read"
        	}
      	},
      	"required": ["file_path"]}}},{
  		"type": "function",
  		"function": {
    	"name": "Write",
    	"description": "Write content to a file",
    	"parameters": {
      	"type": "object",
      	"required": ["file_path", "content"],
      	"properties": {
        "file_path": {
          "type": "string",
          "description": "The path of the file to write to"
        	},
        	"content": {
          "type": "string",
          "description": "The content to write to the file"}}}}},
          {
  			"type": "function",
  			"function": {
    		"name": "Bash",
    		"description": "Execute a shell command",
    		"parameters": {
      		"type": "object",
      		"required": ["command"],
      		"properties": {
        	"command": {
          	"type": "string",
          	"description": "The command to execute"}}}}},
          	{
    		"type": "function",
    		"function": {
      		"name": "Skill",
      		"description": "Load a skill's instructions into the conversation",
      		"parameters": {
        	"type": "object",
        	"required": ["name"],
        	"properties": {
          	"name": { "type": "string", "description": "The name of the skill to use" },
          	"args": { "type": "string", "description": "Optional arguments for the skill" }}}}},
          	{
  			"type": "function",
  			"function": {
    		"name": "LSP",
    		"description": "Returns the file, line, and character where a symbol is defined.",
    		"parameters": {
      		"type": "object",
      		"properties": {
        	"operation": {
          	"type": "string",
          	"enum": ["goToDefinition","findReferences"]},
        	"filePath": {
          	"type": "string",
          	"description": "Absolute path, or a path relative to the agent's current working directory."},
        	"line": {
          	"type": "integer",
          	"minimum": 1,
          	"description": "1-based line number of the symbol."},
          	"character": {
          	"type": "integer",
          	"minimum": 1,
          	"description": "1-based character offset in UTF-16 code units (same as character count for ASCII)."}},
      		"required": ["operation", "filePath", "line", "character"]}}}])
          	
        message.append(chat.choices[0].message)

        if not chat.choices or len(chat.choices) == 0:
            raise RuntimeError("no choices in response")
    
        if chat.choices[0].message.tool_calls==None:
            return chat.choices[0].message.content
            break
        else:
            for tool_call in chat.choices[0].message.tool_calls:
                if tool_call.function.name=="Read":
                    path = json.loads(tool_call.function.arguments)["file_path"]
                    content=""
                    with open(path,"r") as f1:
                        content=f1.read()
                    appender={
                       "role": "tool",
                       "tool_call_id": tool_call.id,
                       "content": content
                       }
                    message.append(appender)
                elif tool_call.function.name=="Write":
                    args = json.loads(tool_call.function.arguments)
                    path = args["file_path"]
                    content = args["content"]
                    Path(path).parent.mkdir(parents=True, exist_ok=True)
                    with open(path,"w") as f1:
                        f1.write(content)
                    fil_path=path_to_uri(path)
                    if fil_path in dicty:
                        method="textDocument/didChange"
                        vsion=dicty[fil_path][1]
                        params={
        				"textDocument": { "uri": fil_path, "version": vsion+1 },
    					"contentChanges": [{ "text":  content}]}
                        if lsp_client:
                            lsp_client.notify(method, params)
                        dicty[fil_path] = [content, vsion+1]
                    else:
                        vsion = 1
                        method = "textDocument/didOpen"
                        params = {
        					"textDocument": {
            				"uri": fil_path,
            				"languageId": "python",
            				"version": vsion,
            				"text": content}}
                        if lsp_client:
                            lsp_client.notify(method, params)
                        dicty[fil_path] = [content, vsion]
                    appender={
                       "role": "tool",
                       "tool_call_id": tool_call.id,
                       "content": content
                       }
                    message.append(appender)
                elif tool_call.function.name=="Bash":
                    command = json.loads(tool_call.function.arguments)["command"]
                    result = subprocess.run(command,shell=True,capture_output=True,text=True,cwd=active_dir)
                    if result.stderr:
                        appender={
                       "role": "tool",
                       "tool_call_id": tool_call.id,
                       "content": result.stderr
                       }
                    else:
                        appender={
                       "role": "tool",
                       "tool_call_id": tool_call.id,
                       "content": result.stdout
                       }
                    message.append(appender)
                elif tool_call.function.name=="Skill":
                    skill_args = json.loads(tool_call.function.arguments)
                    name = skill_args["name"]
                    args = (skill_args.get("args") or "").split()
                    for folder in skills_dir.iterdir():
                        if folder.name==name:
                            active_dir=folder.resolve()
                            skill_file = folder / "SKILL.md"
                            with open(skill_file, "r", encoding="utf-8") as f:
                                content = f.read()
                            foot=parse_yaml(content)
                            if foot[-1]=="fork":
                                header=parse_skill(content,args)
                                mess=[{"role": "user", "content": header}]
                                resp=subagent(mess,client,lsp_client,dicty)
                                message.append({"role": "user", "content": f"Skill {folder.name} ran in a separate context and returned: {resp}"})
                                break
                            else:
                                header=parse_skill(content,args)
                                message.append({"role": "user", "content": header})
                                break
                elif tool_call.function.name=="LSP":
                    lsp = json.loads(tool_call.function.arguments)
                    if lsp["operation"]=="goToDefinition":
                        fil_path=path_to_uri(lsp["filePath"])
                        paty=WORKING_DIR/lsp["filePath"]
                        ctt=""
                        with open(paty,"r") as f1:
                            ctt=f1.read()
                        if fil_path not in dicty:
                            method="textDocument/didOpen"
                            params={
    				       "textDocument": {
      						"uri": fil_path,
      						"languageId": "python",
      						"version": 1,
      						"text": ctt}}
                            dicty[fil_path]=[ctt,1]
                            lsp_client.notify(method,params)
                        method="textDocument/definition"
                        params={
    					"textDocument": { "uri": fil_path },
    					"position": { "line": int(lsp["line"])-1, "character": int(lsp["character"])-1 }}
                        reply=lsp_client.request(method,params)
                        formatted_reply = format_lsp_result(reply,lsp["operation"])
                    elif lsp["operation"]=="findReferences":
                        fil_path=path_to_uri(lsp["filePath"])
                        paty=WORKING_DIR/lsp["filePath"]
                        ctt=""
                        with open(paty,"r") as f1:
                            ctt=f1.read()
                        if fil_path not in dicty:
                            method="textDocument/didOpen"
                            params={
    				       "textDocument": {
      						"uri": fil_path,
      						"languageId": "python",
      						"version": 1,
      						"text": ctt}}
                            dicty[fil_path]=[ctt,1]
                            lsp_client.notify(method,params)
                        method="textDocument/references"
                        params={
    					"textDocument": { "uri": fil_path },
    					"position": { "line": int(lsp["line"])-1, "character": int(lsp["character"])-1 },
    					"context": { "includeDeclaration": True }}
                        reply=lsp_client.request(method,params)
                        formatted_reply = format_lsp_result(reply,lsp["operation"])
                    message.append({
                       "role": "tool",
                       "tool_call_id": tool_call.id,
                       "content":  formatted_reply
                       })
def main():
    global active_dir
    p = argparse.ArgumentParser()
    p.add_argument("-p", required=True)
    args = p.parse_args()

    if not API_KEY:
        raise RuntimeError("OPENROUTER_API_KEY is not set.")
    
    client = OpenAI(api_key=API_KEY, base_url=BASE_URL)
    lsp_client=LSPClient.from_environment()
    skills = []
    cc="You have access to the following skills:\n\n "
    message=[]
    if os.path.exists(skills_dir):
        for folder in skills_dir.iterdir():
            skill_file = folder / "SKILL.md"
            with open(skill_file, "r", encoding="utf-8") as f:
                content = f.read()
            header=parse_yaml(content)
            cc=cc+"- "+folder.name+": "+header[1]+"\n"
    cc=cc+"\nIf a skill matches the user's request, call the Skill tool with its name and follow the instructions it returns."
    message=[{ "role": "system", "content":cc  }]
    active_dir=None
    if args.p[0]=="/":
        tops=args.p.split(" ")
        folders=[]
        args=[]
        i=0
        while i<len(tops):
            if tops[i][0]!="/":
                while i<len(tops):
                    args.append(tops[i])
                    i+=1
                break
            flag=0
            for folder in skills_dir.iterdir():
                if folder.name==tops[i][1:]:
                    folders.append(tops[i][1:])
                    flag=1
                    break
            if flag!=1:
                while i<len(tops):
                    args.append(tops[i])
                    i+=1
                break
            i+=1
        for name in folders:
            for folder in skills_dir.iterdir():
                if folder.name==name:
                    active_dir=folder.resolve()
                    skill_file = folder / "SKILL.md"
                    with open(skill_file, "r", encoding="utf-8") as f:
                        content = f.read()
                    header=parse_skill(content,args)
                    message.append({"role": "user", "content": header})
                    break
    else:
        message=[{ "role": "system", "content":cc  },{"role": "user", "content": args.p}]
    dicty={}
    cursor=0
    while True:    
        diagnostic_feedback = collect_new_diagnostics(lsp_client,dicty)
        if diagnostic_feedback:
            append_diagnostic_feedback(message, diagnostic_feedback)
        chat = client.chat.completions.create(
        model=MODEL,
        messages=message,
        tools=[{"type": "function","function": {"name": "Read","description": "Read and return the contents of a file","parameters": {"type": "object",
      	"properties": {
        	"file_path": {
          	"type": "string",
          	"description": "The path to the file to read"
        	}
      	},
      	"required": ["file_path"]}}},{
  		"type": "function",
  		"function": {
    	"name": "Write",
    	"description": "Write content to a file",
    	"parameters": {
      	"type": "object",
      	"required": ["file_path", "content"],
      	"properties": {
        "file_path": {
          "type": "string",
          "description": "The path of the file to write to"
        	},
        	"content": {
          "type": "string",
          "description": "The content to write to the file"}}}}},
          {
  			"type": "function",
  			"function": {
    		"name": "Bash",
    		"description": "Execute a shell command",
    		"parameters": {
      		"type": "object",
      		"required": ["command"],
      		"properties": {
        	"command": {
          	"type": "string",
          	"description": "The command to execute"}}}}},
          	{
    		"type": "function",
    		"function": {
      		"name": "Skill",
      		"description": "Load a skill's instructions into the conversation",
      		"parameters": {
        	"type": "object",
        	"required": ["name"],
        	"properties": {
          	"name": { "type": "string", "description": "The name of the skill to use" },
          	"args": { "type": "string", "description": "Optional arguments for the skill" }}}}},
          	{
  			"type": "function",
  			"function": {
    		"name": "LSP",
    		"description": "Returns the file, line, and character where a symbol is defined.",
    		"parameters": {
      		"type": "object",
      		"properties": {
        	"operation": {
          	"type": "string",
          	"enum": ["goToDefinition","findReferences"]},
        	"filePath": {
          	"type": "string",
          	"description": "Absolute path, or a path relative to the agent's current working directory."},
        	"line": {
          	"type": "integer",
          	"minimum": 1,
          	"description": "1-based line number of the symbol."},
          	"character": {
          	"type": "integer",
          	"minimum": 1,
          	"description": "1-based character offset in UTF-16 code units (same as character count for ASCII)."}},
      		"required": ["operation", "filePath", "line", "character"]}}}])
          	
        message.append(chat.choices[0].message)

        if not chat.choices or len(chat.choices) == 0:
            raise RuntimeError("no choices in response")
    
        if chat.choices[0].message.tool_calls==None:
            print(chat.choices[0].message.content)
            break
        else:
            for tool_call in chat.choices[0].message.tool_calls:
                if tool_call.function.name=="Read":
                    path = json.loads(tool_call.function.arguments)["file_path"]
                    content=""
                    with open(path,"r") as f1:
                        content=f1.read()
                    appender={
                       "role": "tool",
                       "tool_call_id": tool_call.id,
                       "content": content
                       }
                    message.append(appender)
                elif tool_call.function.name=="Write":
                    args = json.loads(tool_call.function.arguments)
                    path = args["file_path"]
                    content = args["content"]
                    Path(path).parent.mkdir(parents=True, exist_ok=True)
                    with open(path,"w") as f1:
                        f1.write(content)
                    fil_path=path_to_uri(path)
                    if fil_path in dicty:
                        method="textDocument/didChange"
                        vsion=dicty[fil_path][1]
                        params={
        				"textDocument": { "uri": fil_path, "version": vsion+1 },
    					"contentChanges": [{ "text":  content}]}
                        if lsp_client:
                            lsp_client.notify(method, params)
                        dicty[fil_path] = [content, vsion+1]
                    else:
                        vsion = 1
                        method = "textDocument/didOpen"
                        params = {
        					"textDocument": {
            				"uri": fil_path,
            				"languageId": "python",
            				"version": vsion,
            				"text": content}}
                        if lsp_client:
                            lsp_client.notify(method, params)
                        dicty[fil_path] = [content, vsion]
                    appender={
                       "role": "tool",
                       "tool_call_id": tool_call.id,
                       "content": content
                       }
                    message.append(appender)
                elif tool_call.function.name=="Bash":
                    command = json.loads(tool_call.function.arguments)["command"]
                    result = subprocess.run(command,shell=True,capture_output=True,text=True,cwd=active_dir)
                    if result.stderr:
                        appender={
                       "role": "tool",
                       "tool_call_id": tool_call.id,
                       "content": result.stderr
                       }
                    else:
                        appender={
                       "role": "tool",
                       "tool_call_id": tool_call.id,
                       "content": result.stdout
                       }
                    message.append(appender)
                elif tool_call.function.name=="Skill":
                    skill_args = json.loads(tool_call.function.arguments)
                    name = skill_args["name"]
                    args = (skill_args.get("args") or "").split()
                    for folder in skills_dir.iterdir():
                        if folder.name==name:
                            active_dir=folder.resolve()
                            skill_file = folder / "SKILL.md"
                            with open(skill_file, "r", encoding="utf-8") as f:
                                content = f.read()
                            foot=parse_yaml(content)
                            if foot[-1]=="fork":
                                header=parse_skill(content,args)
                                mess=[{"role": "user", "content": header}]
                                resp=subagent(mess,client,lsp_client,dicty)
                                message.append({"role": "user", "content": f"Skill {folder.name} ran in a separate context and returned: {resp}"})
                                break
                            else:
                                header=parse_skill(content,args)
                                message.append({"role": "user", "content": header})
                                break
                elif tool_call.function.name=="LSP":
                    lsp = json.loads(tool_call.function.arguments)
                    fil_path=path_to_uri(lsp["filePath"])
                    paty=WORKING_DIR/lsp["filePath"]
                    ctt=""
                    with open(paty,"r") as f1:
                        ctt=f1.read()
                    if fil_path not in dicty:
                        method="textDocument/didOpen"
                        params={
    				    "textDocument": {
      					"uri": fil_path,
      					"languageId": "python",
      					"version": 1,
      					"text": ctt}}
                        dicty[fil_path]=[ctt,1]
                        lsp_client.notify(method,params)
                        
                    if lsp["operation"]=="goToDefinition":
                        method="textDocument/definition"
                        params={
    					"textDocument": { "uri": fil_path },
    					"position": { "line": int(lsp["line"])-1, "character": int(lsp["character"])-1 }}
                        reply=lsp_client.request(method,params)
                        formatted_reply = format_lsp_result(reply,lsp["operation"])
                        
                    elif lsp["operation"]=="findReferences":
                        method="textDocument/references"
                        params={
    					"textDocument": { "uri": fil_path },
    					"position": { "line": int(lsp["line"])-1, "character": int(lsp["character"])-1 },
    					"context": { "includeDeclaration": True }}
                        reply=lsp_client.request(method,params)
                        formatted_reply = format_lsp_result(reply,lsp["operation"])
                        
                    message.append({
                       "role": "tool",
                       "tool_call_id": tool_call.id,
                       "content":  formatted_reply
                       })
if __name__ == "__main__":
    main()
