from fastapi import FastAPI, Request
import json
import httpx
import os
import shutil
import yaml
from git import Repo
from github import Github
from github import Auth

app = FastAPI()

OLLAMA_API_URL = "http://127.0.0.1:11434/api/generate"
MODEL_NAME = "llama3"
# REPLACE THIS WITH YOUR ACTUAL GITHUB TOKEN (ghp_...)
github_token = os.getenv("GITHUB_TOKEN")

def fetch_baseline_manifest(repo_url, target_path, target_revision, resource_kind, resource_name):
    sandbox_dir = os.path.join(os.getcwd(), "sandbox", "repo_clone")
    
    if os.path.exists(sandbox_dir):
        shutil.rmtree(sandbox_dir)
        
    print(f"\n📂 Cloning '{repo_url}' into sandbox...")
    try:
        repo = Repo.clone_from(repo_url, sandbox_dir)
        if target_revision and target_revision != "HEAD":
            repo.git.checkout(target_revision)
            
        search_dir = os.path.join(sandbox_dir, target_path)
        if not os.path.exists(search_dir):
            return f"Error: Target path '{target_path}' not found."
            
        for root, _, files in os.walk(search_dir):
            for file in files:
                if file.endswith((".yaml", ".yml")):
                    file_path = os.path.join(root, file)
                    
                    with open(file_path, "r") as f:
                        raw_content = f.read()
                        
                    try:
                        docs = yaml.safe_load_all(raw_content)
                        for doc in docs:
                            if doc and isinstance(doc, dict):
                                kind = doc.get("kind")
                                name = doc.get("metadata", {}).get("name")
                                
                                if kind == resource_kind and name == resource_name:
                                    print(f"🎯 Baseline manifest located at: {file_path}")
                                    shutil.rmtree(sandbox_dir)
                                    return yaml.dump(doc) 
                    except yaml.YAMLError:
                        continue 
                        
        shutil.rmtree(sandbox_dir)
        return "Error: Resource manifest not found in the specified path."
        
    except Exception as e:
        if os.path.exists(sandbox_dir):
            shutil.rmtree(sandbox_dir)
        return f"Error interacting with Git: {str(e)}"

def generate_llm_prompt(app_name, repo_url, path, target_revision, drifted_resources, baseline_code):
    return f"""
You are an expert Site Reliability Engineer (SRE) AI Agent specializing in GitOps compliance.

CRITICAL CONFIGURATION DRIFT DETECTED:
- Application Name: {app_name}
- Single Source of Truth Repository: {repo_url}
- Manifest Directory Path: {path}

THE FOLLOWING LIVE INFRASTRUCTURE TARGET HAS DRIFTED:
{json.dumps(drifted_resources, indent=2)}

=== SOURCE OF TRUTH (GIT BASELINE MANIFEST) ===
{baseline_code}
===============================================

INSTRUCTIONS:
1. Analyze the provided Git Baseline Manifest. 
2. Outline the precise `kubectl` command to patch the live cluster to match this exact baseline.
Keep your response concise, professional, and directly actionable. Do not guess file paths.
"""

def create_github_issue(repo_name, app_name, ai_strategy):
    print(f"\n🎫 Opening GitHub Issue on '{repo_name}'...")
    try:
        auth = Auth.Token(GITHUB_TOKEN)
        g = Github(auth=auth)
        repo = g.get_repo(repo_name)
        
        title = f"🚨 Configuration Drift Detected: {app_name}"
        body = f"## Autonomous AI Agent Report\nConfiguration drift was detected in the live cluster for application **{app_name}**.\nThe local Llama 3 SRE Agent has analyzed the Git baseline and provided the following remediation strategy:\n\n---\n{ai_strategy}\n---\n\n**Action Required:** Please review the AI's recommended `kubectl` patch command. If approved, apply the patch or update the Git repository to reflect the intended state."
        
        issue = repo.create_issue(title=title, body=body)
        print(f"✅ Issue successfully created: {issue.html_url}")
        return issue.html_url
    except Exception as e:
        print(f"❌ Failed to create GitHub Issue: {str(e)}")
        return None

@app.post("/webhook")
async def receive_drift_telemetry(request: Request):
    raw_body = await request.body()
    data_str = raw_body.decode("utf-8")
    
    try:
        payload = json.loads(data_str)
        app_name = payload.get("metadata", {}).get("name", "Unknown-App")
        
        source = payload.get("spec", {}).get("source", {})
        repo_url = source.get("repoURL", "Unknown-Repo")
        path = source.get("path", "apps")
        target_revision = source.get("targetRevision", "HEAD")
        
        resources_list = payload.get("status", {}).get("resources", [])
        
        drifted_resources = []
        for res in resources_list:
            if res.get("status") == "OutOfSync":
                drifted_resources.append({
                    "kind": res.get("kind"),
                    "name": res.get("name")
                })
                
        if drifted_resources:
            print("\n🔄 Drift detected! Initiating Git Tooling...")
            
            target_kind = drifted_resources[0]["kind"]
            target_name = drifted_resources[0]["name"]
            
            baseline_yaml = fetch_baseline_manifest(repo_url, path, target_revision, target_kind, target_name)
            ai_prompt = generate_llm_prompt(app_name, repo_url, path, target_revision, drifted_resources, baseline_yaml)
            
            print("\n🔍 [DEBUG] Extracted Baseline YAML payload being sent to AI:")
            print(baseline_yaml)
            print("----------------------------------------------------------\n")
            
            print("🧠 Context grounded. Querying local Ollama instance (Streaming Mode)...\n")
            print("🤖 [OLLAMA AI AGENT REMEDIATION STRATEGY]:")
            print("======================================================================")
            
            async with httpx.AsyncClient(timeout=None) as client:
                full_ai_response = ""
                async with client.stream(
                    "POST",
                    OLLAMA_API_URL,
                    json={
                        "model": MODEL_NAME,
                        "prompt": ai_prompt,
                        "stream": True 
                    }
                ) as response:
                    async for line in response.aiter_lines():
                        if line:
                            try:
                                chunk = json.loads(line)
                                if "response" in chunk:
                                    text_chunk = chunk["response"]
                                    print(text_chunk, end="", flush=True)
                                    full_ai_response += text_chunk
                            except json.JSONDecodeError:
                                pass
                                
            print("\n======================================================================")
            
            github_repo_path = repo_url.replace("https://github.com/", "").replace(".git", "")
            create_github_issue(github_repo_path, app_name, full_ai_response)
            
        else:
            print(f"\n✅ Cluster state is synchronized for '{app_name}'.")
            
    except Exception as e:
        import traceback
        print("\n❌ [CRITICAL ERROR]:")
        traceback.print_exc()
        
    return {"status": "processed"}

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
