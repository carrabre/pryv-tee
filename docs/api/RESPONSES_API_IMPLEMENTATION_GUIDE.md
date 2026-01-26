# Responses API Implementation Guide

Complete reference for implementing OpenAI Responses API features across backend and frontend.

---

## Table of Contents

1. [Overview](#overview)
2. [Server Changes](#server-changes)
3. [Frontend Changes](#frontend-changes)
4. [API Contracts](#api-contracts)
5. [Migration Guide](#migration-guide)
6. [Testing Checklist](#testing-checklist)

---

## Overview

### Current State
- ✅ Basic text generation with Responses API
- ✅ Streaming support
- ✅ PII protection
- ✅ Cost tracking
- ✅ Multiple model support (OpenAI + xAI)

### Features to Add
1. 🔍 **Web Search** - Let AI search the internet
2. 📁 **File Upload & Search** - Query documents
3. 🖼️ **Image Generation** - Create images from text
4. 👁️ **Vision** - Analyze images in chat
5. 📋 **Structured JSON** - Schema-enforced outputs
6. 🛠️ **Enhanced Error Handling** - Better retries and monitoring

### Implementation Timeline
- **Week 1:** Web Search + Infrastructure
- **Week 2:** File Management
- **Week 3:** Vision
- **Week 4:** Image Generation + Structured Output

---

## Server Changes

### Phase 1: Core Infrastructure (Week 1)

#### 1.1 Update `models.py`

**Add capabilities tracking:**
```python
class Model(TypedDict):
    id: ModelId
    name: str
    description: str
    provider: Provider
    base_url: str | None
    api_key: str | None
    input_price: float
    output_price: float
    # NEW FIELDS
    capabilities: list[Literal["text", "vision", "tools", "image_gen"]]
    supports_web_search: bool
    supports_file_search: bool
    max_context_window: int
```

**Update model definitions:**
```python
models: dict[ModelId, Model] = {
    "gpt-5.2": {
        # ... existing fields ...
        "capabilities": ["text", "vision", "tools"],
        "supports_web_search": True,
        "supports_file_search": True,
        "max_context_window": 1000000,
    },
    "gpt-4o": {
        # ... existing fields ...
        "capabilities": ["text", "vision", "tools"],
        "supports_web_search": True,
        "supports_file_search": True,
        "max_context_window": 128000,
    },
    # Update all other models...
}
```

**Add image model definitions:**
```python
IMAGE_MODELS = {
    "gpt-image-1": {
        "id": "gpt-image-1",
        "name": "GPT Image 1",
        "provider": "openai",
        "api_key": OPENAI_API_KEY,
        "pricing": {
            "1024x1024": 0.040,
            "1792x1024": 0.080,
            "1024x1792": 0.080,
        }
    }
}
```

#### 1.2 Update `data_structures.py`

**Add new type definitions:**
```python
from typing import Literal, TypedDict

class Tool(TypedDict, total=False):
    type: Literal["web_search", "file_search", "code_interpreter"]
    options: dict[str, any]

class WebSearchOptions(TypedDict, total=False):
    recency_days: int
    max_results: int
    domains: list[str]

class Attachment(TypedDict):
    file_id: str
    tools: list[Tool]

class ImageInput(TypedDict, total=False):
    url: str
    detail: Literal["low", "high", "auto"]

class ImageRequest(TypedDict):
    prompt: str
    size: Literal["1024x1024", "1792x1024", "1024x1792"]
    model: str

class ResponseFormat(TypedDict):
    type: Literal["json_schema", "json_object"]
    json_schema: dict[str, any]

class FileMetadata(TypedDict):
    file_id: str
    filename: str
    purpose: Literal["file_search", "assistants", "vision"]
    upload_time: int
    size_bytes: int
    cost_incurred: float
    mime_type: str
```

#### 1.3 Update `utils.py`

**Add new constants:**
```python
# File upload limits
MAX_FILE_SIZE_MB = 512
MAX_FILES_PER_USER = 100
ALLOWED_FILE_TYPES = {
    "application/pdf",
    "text/plain",
    "text/markdown",
    "text/csv",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}

# Image limits
MAX_IMAGE_SIZE_MB = 20
ALLOWED_IMAGE_TYPES = {
    "image/jpeg",
    "image/png",
    "image/gif",
    "image/webp",
}
```

---

### Phase 2: Web Search (Week 1)

#### 2.1 Update `ai_functions.py`

**Modify `stream_ai_response` function:**
```python
def stream_ai_response(
    clean_prompt: str,
    model_id: ModelId,
    context: str | None,
    tools: list[Tool] | None = None,  # NEW
    attachments: list[Attachment] | None = None,  # NEW
):
    model = models[model_id]
    
    # Validate tools are supported
    if tools and not model.get("supports_web_search"):
        raise ValueError(f"Model {model_id} does not support tools")
    
    ai = create_secure_openai_client(
        api_key=model["api_key"],
        base_url=model["base_url"],
    )
    
    buffer = ""
    min_buffer_length_for_manip = 96
    
    messages: Iterable[ChatCompletionMessageParam] = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": clean_prompt},
    ]
    
    if context:
        # ... existing context handling ...
        messages.insert(1, {"role": "assistant", "content": context})
    
    # Configure streaming with tools
    if model["provider"] == "openai":
        stream_kwargs = {
            "model": model["id"],
            "input": messages,
        }
        
        # Add tools if provided
        if tools:
            stream_kwargs["tools"] = tools
        
        # Add attachments if provided
        if attachments:
            stream_kwargs["attachments"] = attachments
        
        with ai.responses.stream(**stream_kwargs) as stream:
            for event in stream:
                event_type = getattr(event, "type", None)
                
                # Handle text deltas (existing)
                if event_type in ("response.output_text.delta", "output_text.delta"):
                    delta_text = getattr(event, "delta", "") or ""
                    buffer += delta_text
                    
                    if len(buffer) >= min_buffer_length_for_manip:
                        words = buffer.split(" ")
                        last_word = words.pop() or ""
                        buffer = last_word
                        if words:
                            yield {"type": "text", "words": words}
                
                # Handle tool calls (NEW)
                elif event_type == "tool_call.start":
                    tool_data = {
                        "type": getattr(event, "tool_type", "unknown"),
                        "status": "started",
                    }
                    if hasattr(event, "query"):
                        tool_data["query"] = event.query
                    yield {"type": "tool_call", "data": tool_data}
                
                elif event_type == "tool_call.done":
                    tool_data = {
                        "type": getattr(event, "tool_type", "unknown"),
                        "status": "completed",
                    }
                    if hasattr(event, "result"):
                        tool_data["result"] = event.result
                    yield {"type": "tool_call", "data": tool_data}
                
                # Handle file search results (NEW)
                elif event_type == "file_search.result":
                    yield {
                        "type": "file_search",
                        "data": {
                            "citations": getattr(event, "citations", [])
                        }
                    }
            
            # Flush remaining buffer
            try:
                stream.until_done()
            except Exception:
                pass
    else:
        # xAI path (existing - no tools support yet)
        with ai.chat.completions.stream(
            model=model["id"],
            messages=messages,
        ) as stream:
            for event in stream:
                if event.type == "content.delta":
                    buffer += event.delta
                    
                    if len(buffer) >= min_buffer_length_for_manip:
                        words = buffer.split(" ")
                        last_word = words.pop() or ""
                        buffer = last_word
                        if words:
                            yield {"type": "text", "words": words}
    
    # Final buffer flush
    words = buffer.split(" ")
    if words:
        yield {"type": "text", "words": words}
```

**Modify `get_ai_response` function:**
```python
def get_ai_response(
    model_id: ModelId,
    messages: Iterable[ChatCompletionMessageParam],
    tools: list[Tool] | None = None,  # NEW
    attachments: list[Attachment] | None = None,  # NEW
    response_format: ResponseFormat | None = None,  # NEW
):
    model = models[model_id]
    
    ai = create_secure_openai_client(
        api_key=model["api_key"],
        base_url=model["base_url"],
    )
    
    if model["provider"] == "openai":
        kwargs = {
            "model": model["id"],
            "input": list(messages),
        }
        
        # Add optional parameters
        if tools:
            kwargs["tools"] = tools
        if attachments:
            kwargs["attachments"] = attachments
        if response_format:
            kwargs["response_format"] = response_format
        
        response = ai.responses.create(**kwargs)
        response_text = getattr(response, "output_text", None) or ""
        
        if not response_text:
            # Fallback extraction (existing code)
            try:
                for item in getattr(response, "output", []) or []:
                    if getattr(item, "type", None) == "message":
                        for content in getattr(item, "content", []) or []:
                            if getattr(content, "type", None) == "output_text":
                                response_text = getattr(content, "text", "")
                                if response_text:
                                    break
                        if response_text:
                            break
            except Exception:
                pass
    else:
        completion = ai.chat.completions.create(
            model=model["id"],
            messages=messages,
        )
        response_text = completion.choices[0].message.content
    
    return response_text
```

#### 2.2 Update `app.py` - `/prompt` endpoint

**Modify the `/prompt` endpoint:**
```python
@app.post("/prompt")
def prompt():
    # ... existing validation code ...
    
    json_data = snakeize_json(request.get_json(silent=True) or {})
    
    # ... existing parameter extraction ...
    
    # NEW: Extract tools and attachments
    tools = json_data.get("tools")
    attachment_ids = json_data.get("attachment_ids", [])
    images = json_data.get("images", [])
    response_format = json_data.get("response_format")
    
    # Validate tools
    if tools is not None:
        if not isinstance(tools, list):
            return {"error": "tools must be an array"}, 400
        
        for tool in tools:
            if not isinstance(tool, dict) or "type" not in tool:
                return {"error": "Invalid tool format"}, 400
            
            if tool["type"] not in ("web_search", "file_search"):
                return {"error": f"Unsupported tool type: {tool['type']}"}, 400
    
    # Validate model supports requested tools
    if tools:
        model = models[model_id]
        has_web_search = any(t["type"] == "web_search" for t in tools)
        has_file_search = any(t["type"] == "file_search" for t in tools)
        
        if has_web_search and not model.get("supports_web_search"):
            return {"error": f"Model {model_id} does not support web search"}, 400
        
        if has_file_search and not model.get("supports_file_search"):
            return {"error": f"Model {model_id} does not support file search"}, 400
    
    # Handle attachments
    attachments = None
    if attachment_ids:
        # Verify user owns these files
        try:
            user_files = get_user_files(user_id)
            valid_file_ids = {f["file_id"] for f in user_files.get("files", [])}
            
            attachments = []
            for file_id in attachment_ids:
                if file_id not in valid_file_ids:
                    return {"error": f"File not found or access denied: {file_id}"}, 403
                
                attachments.append({
                    "file_id": file_id,
                    "tools": [{"type": "file_search"}]
                })
        except Exception as e:
            dbg("Error loading user files", e)
            return {"error": "Failed to load attachments"}, 500
    
    # Handle images (vision)
    if images:
        if not isinstance(images, list):
            return {"error": "images must be an array"}, 400
        
        # Check model supports vision
        if "vision" not in models[model_id].get("capabilities", []):
            return {"error": f"Model {model_id} does not support vision"}, 400
        
        # Validate image URLs/data
        for img in images:
            if not isinstance(img, dict) or "url" not in img:
                return {"error": "Invalid image format"}, 400
    
    # ... existing user/chat retrieval and PII handling ...
    
    # ... existing price calculation ...
    
    def ndjson_response():
        assistant_message = {}
        assistant_message_id = generate_uuid()
        assistant_message_parts = []
        has_user_exited = False
        stream_error = None
        output_price_so_far = 0.0
        limit_reached_midstream = False
        
        # Track tool usage
        tools_used = []
        
        try:
            yield json.dumps({
                "piiParameters": pii_parameters,
                "assistantMessageId": assistant_message_id,
                "jobId": job_id,
                "requestId": request_id,
            }) + "\n"
            
            # Build multimodal message if images provided
            final_prompt = clean_prompt
            if images:
                # For now, pass images separately via context
                # Full multimodal support would modify message structure
                pass
            
            # Stream AI response with tools
            for event in stream_ai_response(
                clean_prompt=final_prompt,
                model_id=model_id,
                context=context,
                tools=tools,
                attachments=attachments,
            ):
                event_type = event.get("type")
                
                if event_type == "text":
                    # Existing text handling
                    words = event["words"]
                    chunk_text = " ".join(words)
                    chunk_price = calculate_price_for_text(chunk_text, "output", model_id)
                    
                    projected_total_spend = (
                        user["usd_spent_in_period"]
                        + input_price
                        + output_price_so_far
                        + chunk_price
                    )
                    
                    if (not is_new_period) and projected_total_spend >= limit:
                        limit_reached_midstream = True
                        break
                    
                    assistant_message_parts.extend(words)
                    output_price_so_far += chunk_price
                    yield json.dumps({"w": words}) + "\n"
                
                elif event_type == "tool_call":
                    # NEW: Stream tool call events
                    tool_data = event["data"]
                    tools_used.append(tool_data)
                    yield json.dumps({"toolCall": tool_data}) + "\n"
                
                elif event_type == "file_search":
                    # NEW: Stream file search results
                    yield json.dumps({"fileSearch": event["data"]}) + "\n"
        
        except GeneratorExit:
            dbg("Client disconnected mid-stream")
            has_user_exited = True
        except Exception as e:
            stream_error = e
            try:
                elog_on_pinata(request.path, {"error": str(e), "stage": "stream"})
            except Exception:
                dbg("elog_on_pinata failed during stream error")
        finally:
            # ... existing cleanup and message saving ...
            
            # Save tool usage metadata
            if tools_used and not no_save:
                try:
                    assistant_message["tools_used"] = tools_used
                except Exception:
                    pass
            
            # ... existing user update and final yield ...
    
    return Response(
        stream_with_context(ndjson_response()),
        mimetype="application/x-ndjson",
    )
```

---

### Phase 3: File Management (Week 2)

#### 3.1 Create `file_manager.py`

**New file for file operations:**
```python
"""
File management module for handling uploads, storage, and lifecycle.
"""

import os
from werkzeug.utils import secure_filename
from openai import OpenAI

from models import models
from pinata import save_to_pinata, get_from_pinata, delete_from_pinata
from secure_openai_client import create_secure_openai_client
from utils import now, generate_uuid, MAX_FILE_SIZE_MB, ALLOWED_FILE_TYPES, dbg


def upload_file_to_openai(file_path: str, purpose: str = "file_search") -> dict:
    """
    Upload a file to OpenAI Files API.
    
    Args:
        file_path: Local path to file
        purpose: Purpose of file ("file_search", "assistants", "vision")
    
    Returns:
        Dictionary with file_id and metadata
    """
    client = create_secure_openai_client(
        api_key=os.environ.get("OPENAI_API_KEY")
    )
    
    with open(file_path, "rb") as f:
        file_obj = client.files.create(
            file=f,
            purpose=purpose
        )
    
    return {
        "file_id": file_obj.id,
        "filename": file_obj.filename,
        "bytes": file_obj.bytes,
        "created_at": file_obj.created_at,
    }


def get_user_files(user_id: str) -> dict:
    """
    Get all files for a user from IPFS.
    
    Returns:
        {
            "files": [FileMetadata, ...],
            "total_size_bytes": int,
            "total_cost": float
        }
    """
    try:
        data = get_from_pinata(f"user_files/{user_id}.json")
        return data
    except Exception:
        # Return empty structure if no files yet
        return {
            "files": [],
            "total_size_bytes": 0,
            "total_cost": 0.0
        }


def save_user_files(user_id: str, files_data: dict) -> str:
    """
    Save user files metadata to IPFS.
    
    Returns:
        CID of saved data
    """
    return save_to_pinata(f"user_files/{user_id}.json", files_data)


def add_file_to_user(
    user_id: str,
    file_id: str,
    filename: str,
    size_bytes: int,
    mime_type: str,
    purpose: str = "file_search"
) -> dict:
    """
    Add a file to user's file list.
    
    Returns:
        Updated files data
    """
    files_data = get_user_files(user_id)
    
    # Check if file already exists
    existing = [f for f in files_data["files"] if f["file_id"] == file_id]
    if existing:
        return files_data
    
    # Add new file
    new_file = {
        "file_id": file_id,
        "filename": filename,
        "purpose": purpose,
        "upload_time": now(),
        "size_bytes": size_bytes,
        "cost_incurred": 0.0,
        "mime_type": mime_type,
    }
    
    files_data["files"].append(new_file)
    files_data["total_size_bytes"] = sum(f["size_bytes"] for f in files_data["files"])
    
    # Save to IPFS
    save_user_files(user_id, files_data)
    
    return files_data


def remove_file_from_user(user_id: str, file_id: str) -> dict:
    """
    Remove a file from user's file list and delete from OpenAI.
    
    Returns:
        Updated files data
    """
    files_data = get_user_files(user_id)
    
    # Remove from list
    files_data["files"] = [f for f in files_data["files"] if f["file_id"] != file_id]
    files_data["total_size_bytes"] = sum(f["size_bytes"] for f in files_data["files"])
    
    # Save to IPFS
    save_user_files(user_id, files_data)
    
    # Delete from OpenAI
    try:
        client = create_secure_openai_client(
            api_key=os.environ.get("OPENAI_API_KEY")
        )
        client.files.delete(file_id)
    except Exception as e:
        dbg(f"Failed to delete file from OpenAI: {e}")
    
    return files_data


def validate_file(file, max_size_mb: int = MAX_FILE_SIZE_MB) -> tuple[bool, str]:
    """
    Validate uploaded file.
    
    Returns:
        (is_valid, error_message)
    """
    if not file:
        return False, "No file provided"
    
    if file.filename == "":
        return False, "Empty filename"
    
    # Check file size
    file.seek(0, os.SEEK_END)
    size_bytes = file.tell()
    file.seek(0)
    
    if size_bytes > max_size_mb * 1024 * 1024:
        return False, f"File too large (max {max_size_mb}MB)"
    
    # Check mime type
    mime_type = file.content_type
    if mime_type not in ALLOWED_FILE_TYPES:
        return False, f"File type not allowed: {mime_type}"
    
    return True, ""
```

#### 3.2 Add file endpoints to `app.py`

**New endpoints:**
```python
@app.post("/files/upload")
@proper_casings
def upload_file_endpoint(json_data: dict):
    """
    Upload a file for use with file_search.
    
    Request:
        - file: multipart/form-data file
        - userId: string
        - purpose: "file_search" | "assistants" | "vision"
    
    Response:
        {
            "fileId": string,
            "filename": string,
            "sizeBytes": number,
            "uploadTime": number
        }
    """
    # This endpoint needs multipart handling, not JSON
    if "file" not in request.files:
        return {"error": "No file provided"}, 400
    
    file = request.files["file"]
    user_id = request.form.get("userId")
    purpose = request.form.get("purpose", "file_search")
    
    if not user_id or len(user_id) < MIN_USER_ID_LENGTH:
        return {"error": "Invalid userId"}, 400
    
    # Validate file
    is_valid, error_msg = validate_file(file)
    if not is_valid:
        return {"error": error_msg}, 400
    
    try:
        # Save temporarily
        filename = secure_filename(file.filename)
        temp_path = f"/tmp/{generate_uuid()}_{filename}"
        file.save(temp_path)
        
        # Upload to OpenAI
        openai_file = upload_file_to_openai(temp_path, purpose)
        
        # Add to user's files
        add_file_to_user(
            user_id=user_id,
            file_id=openai_file["file_id"],
            filename=filename,
            size_bytes=openai_file["bytes"],
            mime_type=file.content_type,
            purpose=purpose
        )
        
        # Clean up temp file
        try:
            os.remove(temp_path)
        except Exception:
            pass
        
        return {
            "file_id": openai_file["file_id"],
            "filename": filename,
            "size_bytes": openai_file["bytes"],
            "upload_time": now(),
        }, 200
    
    except Exception as e:
        dbg("File upload error", e)
        elog_on_pinata(request.path, {"error": str(e), "user_id": user_id})
        return {"error": "File upload failed"}, 500


@app.get("/files")
@proper_casings
def list_user_files_endpoint():
    """
    List all files for a user.
    
    Query params:
        - userId: string
    
    Response:
        {
            "files": [
                {
                    "fileId": string,
                    "filename": string,
                    "uploadTime": number,
                    "sizeBytes": number,
                    "purpose": string
                }
            ],
            "totalSizeBytes": number
        }
    """
    user_id = request.args.get("userId")
    
    if not user_id:
        return {"error": "userId required"}, 400
    
    try:
        files_data = get_user_files(user_id)
        return files_data, 200
    except Exception as e:
        dbg("Error listing files", e)
        return {"error": "Failed to list files"}, 500


@app.delete("/files/<file_id>")
@proper_casings
def delete_file_endpoint(file_id: str, json_data: dict):
    """
    Delete a file.
    
    Body:
        { "userId": string }
    
    Response:
        204 No Content
    """
    user_id = json_data.get("user_id")
    
    if not user_id:
        return {"error": "userId required"}, 400
    
    try:
        # Verify user owns this file
        files_data = get_user_files(user_id)
        file_exists = any(f["file_id"] == file_id for f in files_data["files"])
        
        if not file_exists:
            return {"error": "File not found or access denied"}, 404
        
        # Remove file
        remove_file_from_user(user_id, file_id)
        
        return "", 204
    
    except Exception as e:
        dbg("Error deleting file", e)
        return {"error": "Failed to delete file"}, 500
```

**Add imports:**
```python
from file_manager import (
    validate_file,
    upload_file_to_openai,
    get_user_files,
    add_file_to_user,
    remove_file_from_user,
)
from werkzeug.utils import secure_filename
```

---

### Phase 4: Vision Support (Week 3)

#### 4.1 Update `app.py` - `/prompt` for multimodal messages

**Modify message building in `/prompt`:**
```python
# In the prompt() function, after PII handling:

# Build message content (text + images)
if images:
    # Multimodal message format
    content_parts = [
        {"type": "input_text", "text": clean_prompt}
    ]
    
    for img in images:
        content_parts.append({
            "type": "input_image",
            "image_url": img["url"],
            "detail": img.get("detail", "auto")
        })
    
    # Update the user message to use content array
    # This will be passed to stream_ai_response
    # which will construct the proper message format
else:
    # Text-only (existing behavior)
    content_parts = clean_prompt
```

#### 4.2 Update `ai_functions.py` for multimodal

**Modify message construction in `stream_ai_response`:**
```python
def stream_ai_response(
    clean_prompt: str | list,  # Can now be list of content parts
    model_id: ModelId,
    context: str | None,
    tools: list[Tool] | None = None,
    attachments: list[Attachment] | None = None,
):
    # ... existing setup ...
    
    # Build user message (handle both text and multimodal)
    if isinstance(clean_prompt, list):
        # Multimodal content
        user_message = {
            "role": "user",
            "content": clean_prompt
        }
    else:
        # Text only
        user_message = {
            "role": "user",
            "content": clean_prompt
        }
    
    messages: Iterable[ChatCompletionMessageParam] = [
        {"role": "system", "content": SYSTEM_PROMPT},
        user_message,
    ]
    
    # ... rest of existing code ...
```

#### 4.3 Add vision token counting

**Add to `ai_functions.py`:**
```python
def count_image_tokens(image_detail: str = "auto", width: int = 1024, height: int = 1024) -> int:
    """
    Calculate token cost for vision images.
    Based on OpenAI's vision pricing formula.
    
    Args:
        image_detail: "low", "high", or "auto"
        width: Image width in pixels
        height: Image height in pixels
    
    Returns:
        Estimated token count
    """
    if image_detail == "low":
        return 85  # Fixed cost for low detail
    
    # High detail calculation
    # Scale to fit 2048x2048, then calculate 512px tiles
    scale = min(2048 / width, 2048 / height, 1.0)
    scaled_width = int(width * scale)
    scaled_height = int(height * scale)
    
    # Calculate tiles (512x512 each)
    tiles_width = (scaled_width + 511) // 512
    tiles_height = (scaled_height + 511) // 512
    num_tiles = tiles_width * tiles_height
    
    # 170 tokens per tile + 85 base
    return (num_tiles * 170) + 85


def calculate_vision_cost(images: list[ImageInput], model_id: ModelId) -> float:
    """
    Calculate cost for vision API call.
    
    Returns:
        Cost in USD
    """
    model = models[model_id]
    total_tokens = 0
    
    for img in images:
        detail = img.get("detail", "auto")
        # Default to 1024x1024 if dimensions not provided
        tokens = count_image_tokens(detail, 1024, 1024)
        total_tokens += tokens
    
    # Use input pricing per million tokens
    price_per_million = model["input_price"]
    return (total_tokens / 1_000_000) * price_per_million
```

---

### Phase 5: Image Generation (Week 4)

#### 5.1 Create `image_functions.py`

**New file:**
```python
"""
Image generation and editing functions using OpenAI Images API.
"""

from openai import OpenAI
from models import IMAGE_MODELS
from secure_openai_client import create_secure_openai_client
from utils import now, dbg


def generate_image(
    prompt: str,
    size: str = "1024x1024",
    model: str = "gpt-image-1",
    user_id: str | None = None
) -> dict:
    """
    Generate an image using OpenAI Images API.
    
    Args:
        prompt: Text description of image
        size: Image size ("1024x1024", "1792x1024", "1024x1792")
        model: Image model to use
        user_id: Optional user ID for tracking
    
    Returns:
        {
            "image_url": str,
            "prompt": str,
            "size": str,
            "cost": float,
            "created_at": int
        }
    """
    if model not in IMAGE_MODELS:
        raise ValueError(f"Unknown image model: {model}")
    
    model_config = IMAGE_MODELS[model]
    
    client = create_secure_openai_client(
        api_key=model_config["api_key"]
    )
    
    response = client.images.generate(
        model=model,
        prompt=prompt,
        size=size,
        n=1
    )
    
    # Calculate cost
    cost = model_config["pricing"].get(size, 0.040)
    
    result = {
        "image_url": response.data[0].url,
        "prompt": prompt,
        "size": size,
        "cost": cost,
        "created_at": now(),
    }
    
    # Optionally save to user's history
    if user_id:
        try:
            save_image_generation(user_id, result)
        except Exception as e:
            dbg("Failed to save image generation", e)
    
    return result


def edit_image(
    image_path: str,
    prompt: str,
    mask_path: str | None = None,
    size: str = "1024x1024",
    model: str = "gpt-image-1"
) -> dict:
    """
    Edit an existing image using OpenAI Images API.
    
    Args:
        image_path: Path to input image
        prompt: Description of desired edit
        mask_path: Optional path to mask image
        size: Output size
        model: Image model to use
    
    Returns:
        Same format as generate_image()
    """
    if model not in IMAGE_MODELS:
        raise ValueError(f"Unknown image model: {model}")
    
    model_config = IMAGE_MODELS[model]
    
    client = create_secure_openai_client(
        api_key=model_config["api_key"]
    )
    
    with open(image_path, "rb") as image_file:
        if mask_path:
            with open(mask_path, "rb") as mask_file:
                response = client.images.edit(
                    model=model,
                    image=image_file,
                    mask=mask_file,
                    prompt=prompt,
                    size=size,
                    n=1
                )
        else:
            response = client.images.edit(
                model=model,
                image=image_file,
                prompt=prompt,
                size=size,
                n=1
            )
    
    cost = model_config["pricing"].get(size, 0.040)
    
    return {
        "image_url": response.data[0].url,
        "prompt": prompt,
        "size": size,
        "cost": cost,
        "created_at": now(),
    }


def save_image_generation(user_id: str, image_data: dict) -> None:
    """
    Save image generation to user's history on IPFS.
    """
    from pinata import get_from_pinata, save_to_pinata
    
    try:
        history = get_from_pinata(f"image_history/{user_id}.json")
    except Exception:
        history = {"images": []}
    
    history["images"].append(image_data)
    
    # Keep only last 100 images
    if len(history["images"]) > 100:
        history["images"] = history["images"][-100:]
    
    save_to_pinata(f"image_history/{user_id}.json", history)


def get_user_image_history(user_id: str) -> list[dict]:
    """
    Get user's image generation history.
    
    Returns:
        List of image generation records
    """
    from pinata import get_from_pinata
    
    try:
        history = get_from_pinata(f"image_history/{user_id}.json")
        return history.get("images", [])
    except Exception:
        return []
```

#### 5.2 Add image endpoints to `app.py`

**New endpoints:**
```python
@app.post("/images/generate")
@proper_casings
def generate_image_endpoint(json_data: dict):
    """
    Generate an image from text.
    
    Request:
        {
            "prompt": string,
            "userId": string,
            "size": "1024x1024" | "1792x1024" | "1024x1792",
            "model": "gpt-image-1"
        }
    
    Response:
        {
            "imageUrl": string,
            "cost": number,
            "createdAt": number
        }
    """
    prompt = json_data.get("prompt")
    user_id = json_data.get("user_id")
    size = json_data.get("size", "1024x1024")
    model = json_data.get("model", "gpt-image-1")
    
    # Validation
    if not prompt or not isinstance(prompt, str):
        return {"error": "prompt is required"}, 400
    
    if not user_id or len(user_id) < MIN_USER_ID_LENGTH:
        return {"error": "Invalid userId"}, 400
    
    if size not in ("1024x1024", "1792x1024", "1024x1792"):
        return {"error": "Invalid size"}, 400
    
    # Check user limits
    (user, old_user_file_id) = get_user(user_id)
    limit = plans[user["tier"]]["max_usd_spent"]
    
    # Estimate cost
    from image_functions import IMAGE_MODELS
    estimated_cost = IMAGE_MODELS[model]["pricing"][size]
    
    # Check if user can afford it
    current_time_in_period = now() - user["period_begin_time"]
    is_new_period = current_time_in_period > MONTH_MILLISECONDS
    
    if not is_new_period and (user["usd_spent_in_period"] + estimated_cost) >= limit:
        time_until_reset = MONTH_MILLISECONDS - current_time_in_period
        days_until_reset = round(time_until_reset / 1000 / 60 / 60 / 24, 1)
        return {
            "limit_reached": True,
            "timeUntilReset": time_until_reset,
            "daysUntilReset": days_until_reset,
        }, 200
    
    try:
        from image_functions import generate_image
        
        result = generate_image(
            prompt=prompt,
            size=size,
            model=model,
            user_id=user_id
        )
        
        # Update user spending
        user["usd_spent_in_period"] += result["cost"]
        if is_new_period:
            user["period_begin_time"] = now()
            user["usd_spent_in_period"] = result["cost"]
        
        save_user(user, user_id, old_user_file_id)
        
        return {
            "image_url": result["image_url"],
            "cost": result["cost"],
            "created_at": result["created_at"],
        }, 200
    
    except Exception as e:
        dbg("Image generation error", e)
        elog_on_pinata(request.path, {"error": str(e), "user_id": user_id})
        return {"error": "Image generation failed"}, 500


@app.get("/images/history")
@proper_casings
def get_image_history_endpoint():
    """
    Get user's image generation history.
    
    Query params:
        - userId: string
    
    Response:
        {
            "images": [
                {
                    "imageUrl": string,
                    "prompt": string,
                    "size": string,
                    "cost": number,
                    "createdAt": number
                }
            ]
        }
    """
    user_id = request.args.get("userId")
    
    if not user_id:
        return {"error": "userId required"}, 400
    
    try:
        from image_functions import get_user_image_history
        
        images = get_user_image_history(user_id)
        return {"images": images}, 200
    
    except Exception as e:
        dbg("Error getting image history", e)
        return {"error": "Failed to get history"}, 500
```

---

### Phase 6: Structured Output (Week 4)

#### 6.1 Create `schemas.py`

**Common JSON schemas:**
```python
"""
Common JSON schemas for structured outputs.
"""

COMMON_SCHEMAS = {
    "data_extraction": {
        "name": "DataExtraction",
        "strict": True,
        "schema": {
            "type": "object",
            "properties": {
                "entities": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "name": {"type": "string"},
                            "type": {"type": "string"},
                            "value": {"type": "string"}
                        },
                        "required": ["name", "type", "value"],
                        "additionalProperties": False
                    }
                },
                "summary": {"type": "string"}
            },
            "required": ["entities", "summary"],
            "additionalProperties": False
        }
    },
    
    "classification": {
        "name": "Classification",
        "strict": True,
        "schema": {
            "type": "object",
            "properties": {
                "category": {"type": "string"},
                "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                "reasoning": {"type": "string"}
            },
            "required": ["category", "confidence"],
            "additionalProperties": False
        }
    },
    
    "key_value_extraction": {
        "name": "KeyValueExtraction",
        "strict": True,
        "schema": {
            "type": "object",
            "properties": {
                "data": {
                    "type": "object",
                    "additionalProperties": {"type": "string"}
                }
            },
            "required": ["data"],
            "additionalProperties": False
        }
    }
}


def validate_schema(schema: dict) -> tuple[bool, str]:
    """
    Validate a JSON schema.
    
    Returns:
        (is_valid, error_message)
    """
    if not isinstance(schema, dict):
        return False, "Schema must be a dictionary"
    
    if "type" not in schema:
        return False, "Schema must have a 'type' field"
    
    if "properties" not in schema:
        return False, "Schema must have 'properties'"
    
    return True, ""
```

#### 6.2 Add structured output endpoint

**Add to `app.py`:**
```python
@app.post("/prompt/structured")
@proper_casings
def structured_prompt(json_data: dict):
    """
    Execute a prompt with guaranteed JSON schema output.
    
    Request:
        {
            "prompt": string,
            "userId": string,
            "modelId": string,
            "schema": {
                "name": string,
                "schema": JSONSchema
            }
        }
    
    Response:
        {
            "result": object,  // Matches provided schema
            "cost": number
        }
    """
    prompt = json_data.get("prompt")
    user_id = json_data.get("user_id")
    model_id = json_data.get("model_id")
    schema = json_data.get("schema")
    
    # Validation
    if not all([prompt, user_id, model_id, schema]):
        return {"error": "Missing required fields"}, 400
    
    if model_id not in models:
        return {"error": "Invalid modelId"}, 400
    
    # Validate schema
    from schemas import validate_schema
    is_valid, error_msg = validate_schema(schema.get("schema", {}))
    if not is_valid:
        return {"error": f"Invalid schema: {error_msg}"}, 400
    
    # Check user limits
    (user, old_user_file_id) = get_user(user_id)
    limit = plans[user["tier"]]["max_usd_spent"]
    
    current_time_in_period = now() - user["period_begin_time"]
    is_new_period = current_time_in_period > MONTH_MILLISECONDS
    
    if not is_new_period and user["usd_spent_in_period"] >= limit:
        return {"error": "Spending limit reached"}, 429
    
    try:
        # Calculate input cost
        input_cost = calculate_price_for_text(prompt, "input", model_id)
        
        if not is_new_period and (user["usd_spent_in_period"] + input_cost) >= limit:
            return {"error": "Insufficient budget"}, 429
        
        # Make API call with response_format
        response_format = {
            "type": "json_schema",
            "json_schema": schema
        }
        
        response_text = get_ai_response(
            model_id=model_id,
            messages=[
                {"role": "system", "content": "You are a helpful assistant that outputs JSON."},
                {"role": "user", "content": prompt}
            ],
            response_format=response_format
        )
        
        # Parse JSON result
        import json
        result = json.loads(response_text)
        
        # Calculate output cost
        output_cost = calculate_price_for_text(response_text, "output", model_id)
        total_cost = input_cost + output_cost
        
        # Update user spending
        user["usd_spent_in_period"] += total_cost
        if is_new_period:
            user["period_begin_time"] = now()
            user["usd_spent_in_period"] = total_cost
        
        save_user(user, user_id, old_user_file_id)
        
        return {
            "result": result,
            "cost": total_cost,
        }, 200
    
    except json.JSONDecodeError as e:
        dbg("Failed to parse structured output", e)
        return {"error": "Invalid JSON in response"}, 500
    
    except Exception as e:
        dbg("Structured prompt error", e)
        elog_on_pinata(request.path, {"error": str(e), "user_id": user_id})
        return {"error": "Request failed"}, 500
```

---

### Phase 7: Enhanced Error Handling

#### 7.1 Update `secure_openai_client.py`

**Improve retry logic:**
```python
def request(self, method, url, **kwargs):
    """Enhanced request with rate limit and retry handling."""
    attempts = self._retries + 1
    last_exc = None
    method_upper = str(method).upper()
    
    for attempt in range(attempts):
        try:
            response = super().request(method, url, **kwargs)
            
            # Handle rate limits (429)
            if response.status_code == 429:
                retry_after = response.headers.get("Retry-After", "60")
                try:
                    wait_seconds = int(retry_after)
                except ValueError:
                    wait_seconds = 60
                
                if attempt < self._retries:
                    time.sleep(wait_seconds)
                    continue
            
            # Handle server errors (5xx)
            if 500 <= response.status_code < 600:
                if attempt < self._retries and method_upper in self._retry_on_methods:
                    sleep_s = self._backoff * (2 ** attempt)
                    time.sleep(sleep_s)
                    continue
            
            return response
            
        except (
            httpx.ReadError,
            httpx.ConnectError,
            httpx.RemoteProtocolError,
            httpx.WriteError,
            httpx.TimeoutException,
        ) as exc:
            last_exc = exc
            
            if method_upper not in self._retry_on_methods:
                break
            
            if attempt >= self._retries:
                break
            
            sleep_s = self._backoff * (2 ** attempt)
            time.sleep(sleep_s)
            continue
    
    # Exhausted retries
    if last_exc:
        raise last_exc
    
    return response
```

#### 7.2 Add telemetry module

**Create `telemetry.py`:**
```python
"""
Telemetry and monitoring utilities.
"""

from utils import now, dbg
from pinata import elog_on_pinata


def log_feature_usage(
    user_id: str,
    feature: str,
    metadata: dict | None = None
) -> None:
    """
    Log feature usage for analytics.
    
    Args:
        user_id: User identifier
        feature: Feature name (e.g., "web_search", "image_gen")
        metadata: Additional data to log
    """
    log_data = {
        "user_id": user_id,
        "feature": feature,
        "timestamp": now(),
        **(metadata or {})
    }
    
    try:
        elog_on_pinata(f"/features/{feature}", log_data)
    except Exception as e:
        dbg(f"Failed to log feature usage: {e}")


def log_api_error(
    endpoint: str,
    error: Exception,
    context: dict | None = None
) -> None:
    """
    Log API errors for debugging.
    
    Args:
        endpoint: API endpoint path
        error: Exception that occurred
        context: Additional context data
    """
    error_data = {
        "endpoint": endpoint,
        "error_type": type(error).__name__,
        "error_message": str(error),
        "timestamp": now(),
        **(context or {})
    }
    
    try:
        elog_on_pinata(endpoint, error_data)
    except Exception as e:
        dbg(f"Failed to log API error: {e}")


def track_tool_usage(user_id: str, tool_type: str, success: bool) -> None:
    """Track tool usage statistics."""
    log_feature_usage(
        user_id=user_id,
        feature=f"tool_{tool_type}",
        metadata={"success": success}
    )
```

#### 7.3 Update user object in `pinata.py`

**Add feature tracking:**
```python
def get_user(user_id: str) -> tuple[dict, str | None]:
    """Get or create user."""
    # ... existing code ...
    
    # Add default feature usage tracking if not present
    if "feature_usage" not in user:
        user["feature_usage"] = {
            "web_searches": 0,
            "file_searches": 0,
            "images_generated": 0,
            "vision_queries": 0,
            "structured_outputs": 0
        }
    
    return (user, file_id)
```

---

## Frontend Changes

### Phase 1: Type Definitions (Day 1)

#### Update `types.ts` (or equivalent)

```typescript
// New types for Responses API features

export type ToolType = "web_search" | "file_search";

export interface Tool {
  type: ToolType;
  options?: {
    recencyDays?: number;
    maxResults?: number;
    domains?: string[];
  };
}

export interface Attachment {
  fileId: string;
  tools: Tool[];
}

export interface ImageInput {
  url: string;
  detail?: "low" | "high" | "auto";
}

export interface FileMetadata {
  fileId: string;
  filename: string;
  uploadTime: number;
  sizeBytes: number;
  purpose: "file_search" | "assistants" | "vision";
  mimeType: string;
}

export interface ImageGeneration {
  imageUrl: string;
  prompt: string;
  size: string;
  cost: number;
  createdAt: number;
}

export interface ResponseFormat {
  type: "json_schema" | "json_object";
  jsonSchema?: {
    name: string;
    schema: Record<string, any>;
  };
}

// Update PromptRequest to include new fields
export interface PromptRequest {
  message: {
    id: string;
    content: string;
    role: "user" | "assistant";
    createdAt: number;
  };
  modelId: string;
  userId: string;
  chatId: string;
  context?: string;
  noSave?: boolean;
  noPiiRedaction?: boolean;
  // NEW FIELDS
  tools?: Tool[];
  attachmentIds?: string[];
  images?: ImageInput[];
  responseFormat?: ResponseFormat;
}

// New event types in NDJSON stream
export interface ToolCallEvent {
  toolCall: {
    type: string;
    status: "started" | "completed" | "error";
    query?: string;
    results?: Array<{
      title: string;
      url: string;
      snippet: string;
    }>;
    error?: string;
  };
}

export interface FileSearchEvent {
  fileSearch: {
    status: "searching" | "found" | "error";
    fileCount?: number;
    citations?: Array<{
      filename: string;
      page?: number;
      snippet: string;
    }>;
  };
}

// Update StreamEvent union type
export type StreamEvent =
  | { piiParameters: Record<string, string>; assistantMessageId: string; jobId: string; requestId: string }
  | { w: string[] }
  | { complete: true; limitReached?: boolean; geminiMetadata?: any }
  | { error: { code: string; message: string } }
  | ToolCallEvent
  | FileSearchEvent;
```

---

### Phase 2: Web Search UI (Day 2)

#### 2.1 Create `WebSearchToggle.tsx`

```typescript
import React from "react";

interface WebSearchToggleProps {
  enabled: boolean;
  onChange: (enabled: boolean) => void;
  disabled?: boolean;
}

export const WebSearchToggle: React.FC<WebSearchToggleProps> = ({
  enabled,
  onChange,
  disabled = false,
}) => {
  return (
    <div className="web-search-toggle">
      <label>
        <input
          type="checkbox"
          checked={enabled}
          onChange={(e) => onChange(e.target.checked)}
          disabled={disabled}
        />
        <span className="toggle-label">
          🔍 Enable Web Search
          {enabled && <span className="cost-badge">+$0.005/query</span>}
        </span>
      </label>
    </div>
  );
};
```

#### 2.2 Update Chat Input Component

```typescript
// In your ChatInput component
import { WebSearchToggle } from "./WebSearchToggle";
import { Tool } from "../types";

export const ChatInput: React.FC = () => {
  const [webSearchEnabled, setWebSearchEnabled] = useState(false);
  
  const handleSendMessage = async (message: string) => {
    // Build tools array if web search enabled
    const tools: Tool[] = webSearchEnabled
      ? [{ type: "web_search" }]
      : [];
    
    const request: PromptRequest = {
      // ... existing fields ...
      tools: tools.length > 0 ? tools : undefined,
    };
    
    await sendPrompt(request);
  };
  
  return (
    <div className="chat-input">
      <WebSearchToggle
        enabled={webSearchEnabled}
        onChange={setWebSearchEnabled}
      />
      {/* ... rest of input UI ... */}
    </div>
  );
};
```

#### 2.3 Create Citation Display Component

```typescript
import React from "react";

interface Citation {
  title: string;
  url: string;
  snippet: string;
}

interface CitationsDisplayProps {
  citations: Citation[];
}

export const CitationsDisplay: React.FC<CitationsDisplayProps> = ({
  citations,
}) => {
  if (citations.length === 0) return null;
  
  return (
    <div className="citations">
      <h4>🔗 Sources</h4>
      <ul>
        {citations.map((citation, idx) => (
          <li key={idx}>
            <a href={citation.url} target="_blank" rel="noopener noreferrer">
              {citation.title}
            </a>
            {citation.snippet && <p className="snippet">{citation.snippet}</p>}
          </li>
        ))}
      </ul>
    </div>
  );
};
```

#### 2.4 Update Stream Handler

```typescript
// In your NDJSON stream handler
const handleStreamEvent = (event: StreamEvent) => {
  if ("toolCall" in event) {
    const { toolCall } = event;
    
    if (toolCall.status === "started") {
      // Show "Searching the web..." indicator
      setSearching(true);
      setSearchQuery(toolCall.query || "");
    } else if (toolCall.status === "completed") {
      setSearching(false);
      if (toolCall.results) {
        setCitations(toolCall.results);
      }
    } else if (toolCall.status === "error") {
      setSearching(false);
      setError("Web search failed");
    }
  }
  
  // ... handle other event types ...
};
```

---

### Phase 3: File Upload UI (Days 3-5)

#### 3.1 Create `FileUpload.tsx`

```typescript
import React, { useState } from "react";
import { uploadFile } from "../api/files";
import { FileMetadata } from "../types";

interface FileUploadProps {
  userId: string;
  onUploadComplete: (file: FileMetadata) => void;
}

export const FileUpload: React.FC<FileUploadProps> = ({
  userId,
  onUploadComplete,
}) => {
  const [uploading, setUploading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  
  const handleFileSelect = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;
    
    // Validate file size (512MB max)
    if (file.size > 512 * 1024 * 1024) {
      setError("File too large (max 512MB)");
      return;
    }
    
    setUploading(true);
    setError(null);
    
    try {
      const result = await uploadFile(file, userId);
      onUploadComplete(result);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Upload failed");
    } finally {
      setUploading(false);
    }
  };
  
  return (
    <div className="file-upload">
      <label className="upload-button">
        📎 Upload File
        <input
          type="file"
          onChange={handleFileSelect}
          disabled={uploading}
          accept=".pdf,.txt,.md,.csv,.docx,.xlsx"
          style={{ display: "none" }}
        />
      </label>
      
      {uploading && <div className="spinner">Uploading...</div>}
      {error && <div className="error">{error}</div>}
    </div>
  );
};
```

#### 3.2 Create `FileList.tsx`

```typescript
import React from "react";
import { FileMetadata } from "../types";

interface FileListProps {
  files: FileMetadata[];
  selectedFiles: string[];
  onToggleFile: (fileId: string) => void;
  onDeleteFile: (fileId: string) => void;
}

export const FileList: React.FC<FileListProps> = ({
  files,
  selectedFiles,
  onToggleFile,
  onDeleteFile,
}) => {
  const formatFileSize = (bytes: number) => {
    if (bytes < 1024) return `${bytes} B`;
    if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
    return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
  };
  
  return (
    <div className="file-list">
      <h3>📁 Your Files</h3>
      {files.length === 0 ? (
        <p className="empty-state">No files uploaded yet</p>
      ) : (
        <ul>
          {files.map((file) => (
            <li key={file.fileId} className="file-item">
              <label>
                <input
                  type="checkbox"
                  checked={selectedFiles.includes(file.fileId)}
                  onChange={() => onToggleFile(file.fileId)}
                />
                <span className="filename">{file.filename}</span>
                <span className="filesize">{formatFileSize(file.sizeBytes)}</span>
              </label>
              <button
                onClick={() => onDeleteFile(file.fileId)}
                className="delete-button"
                title="Delete file"
              >
                🗑️
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
};
```

#### 3.3 Create API client functions

**Create `api/files.ts`:**
```typescript
import { FileMetadata } from "../types";

export async function uploadFile(
  file: File,
  userId: string
): Promise<FileMetadata> {
  const formData = new FormData();
  formData.append("file", file);
  formData.append("userId", userId);
  formData.append("purpose", "file_search");
  
  const response = await fetch("/files/upload", {
    method: "POST",
    body: formData,
  });
  
  if (!response.ok) {
    const error = await response.json();
    throw new Error(error.error || "Upload failed");
  }
  
  return response.json();
}

export async function listUserFiles(
  userId: string
): Promise<{ files: FileMetadata[]; totalSizeBytes: number }> {
  const response = await fetch(`/files?userId=${encodeURIComponent(userId)}`);
  
  if (!response.ok) {
    throw new Error("Failed to list files");
  }
  
  return response.json();
}

export async function deleteFile(
  fileId: string,
  userId: string
): Promise<void> {
  const response = await fetch(`/files/${fileId}`, {
    method: "DELETE",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ userId }),
  });
  
  if (!response.ok) {
    throw new Error("Failed to delete file");
  }
}
```

#### 3.4 Integrate into Chat

```typescript
// In your Chat component
import { FileUpload } from "./FileUpload";
import { FileList } from "./FileList";
import { listUserFiles } from "../api/files";

export const Chat: React.FC = () => {
  const [userFiles, setUserFiles] = useState<FileMetadata[]>([]);
  const [selectedFiles, setSelectedFiles] = useState<string[]>([]);
  
  useEffect(() => {
    loadUserFiles();
  }, [userId]);
  
  const loadUserFiles = async () => {
    const { files } = await listUserFiles(userId);
    setUserFiles(files);
  };
  
  const handleSendMessage = async (message: string) => {
    // Include selected files as attachments
    const tools: Tool[] = [];
    
    if (selectedFiles.length > 0) {
      tools.push({ type: "file_search" });
    }
    
    const request: PromptRequest = {
      // ... existing fields ...
      tools: tools.length > 0 ? tools : undefined,
      attachmentIds: selectedFiles.length > 0 ? selectedFiles : undefined,
    };
    
    await sendPrompt(request);
  };
  
  return (
    <div className="chat">
      <div className="sidebar">
        <FileUpload
          userId={userId}
          onUploadComplete={loadUserFiles}
        />
        <FileList
          files={userFiles}
          selectedFiles={selectedFiles}
          onToggleFile={(id) => {
            setSelectedFiles((prev) =>
              prev.includes(id)
                ? prev.filter((f) => f !== id)
                : [...prev, id]
            );
          }}
          onDeleteFile={async (id) => {
            await deleteFile(id, userId);
            await loadUserFiles();
          }}
        />
      </div>
      
      <div className="chat-area">
        {/* ... existing chat UI ... */}
      </div>
    </div>
  );
};
```

---

### Phase 4: Vision (Image Input) (Day 6)

#### 4.1 Create `ImageUpload.tsx`

```typescript
import React, { useState } from "react";
import { ImageInput } from "../types";

interface ImageUploadProps {
  onImagesSelected: (images: ImageInput[]) => void;
  maxImages?: number;
}

export const ImageUpload: React.FC<ImageUploadProps> = ({
  onImagesSelected,
  maxImages = 4,
}) => {
  const [images, setImages] = useState<ImageInput[]>([]);
  
  const handleFileSelect = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const files = Array.from(e.target.files || []);
    
    if (files.length + images.length > maxImages) {
      alert(`Maximum ${maxImages} images allowed`);
      return;
    }
    
    const newImages: ImageInput[] = await Promise.all(
      files.map(async (file) => {
        // Option 1: Convert to base64
        const base64 = await fileToBase64(file);
        return {
          url: `data:${file.type};base64,${base64}`,
          detail: "auto",
        };
        
        // Option 2: Upload to your server/CDN first
        // const url = await uploadImageToServer(file);
        // return { url, detail: "auto" };
      })
    );
    
    const updatedImages = [...images, ...newImages];
    setImages(updatedImages);
    onImagesSelected(updatedImages);
  };
  
  const removeImage = (index: number) => {
    const updated = images.filter((_, i) => i !== index);
    setImages(updated);
    onImagesSelected(updated);
  };
  
  const fileToBase64 = (file: File): Promise<string> => {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => {
        const result = reader.result as string;
        const base64 = result.split(",")[1];
        resolve(base64);
      };
      reader.onerror = reject;
      reader.readAsDataURL(file);
    });
  };
  
  return (
    <div className="image-upload">
      <label className="upload-button">
        🖼️ Add Images
        <input
          type="file"
          multiple
          accept="image/*"
          onChange={handleFileSelect}
          style={{ display: "none" }}
        />
      </label>
      
      {images.length > 0 && (
        <div className="image-previews">
          {images.map((img, idx) => (
            <div key={idx} className="image-preview">
              <img src={img.url} alt={`Upload ${idx + 1}`} />
              <button onClick={() => removeImage(idx)} className="remove-btn">
                ✕
              </button>
            </div>
          ))}
        </div>
      )}
    </div>
  );
};
```

#### 4.2 Integrate into Chat Input

```typescript
// In ChatInput component
import { ImageUpload } from "./ImageUpload";

export const ChatInput: React.FC = () => {
  const [message, setMessage] = useState("");
  const [images, setImages] = useState<ImageInput[]>([]);
  
  const handleSend = async () => {
    const request: PromptRequest = {
      // ... existing fields ...
      images: images.length > 0 ? images : undefined,
    };
    
    await sendPrompt(request);
    
    // Clear images after sending
    setImages([]);
  };
  
  return (
    <div className="chat-input">
      <ImageUpload onImagesSelected={setImages} />
      <textarea value={message} onChange={(e) => setMessage(e.target.value)} />
      <button onClick={handleSend}>Send</button>
    </div>
  );
};
```

---

### Phase 5: Image Generation (Days 7-8)

#### 5.1 Create `ImageGenerator.tsx`

```typescript
import React, { useState } from "react";
import { generateImage, getImageHistory } from "../api/images";
import { ImageGeneration } from "../types";

interface ImageGeneratorProps {
  userId: string;
}

export const ImageGenerator: React.FC<ImageGeneratorProps> = ({ userId }) => {
  const [prompt, setPrompt] = useState("");
  const [size, setSize] = useState<"1024x1024" | "1792x1024" | "1024x1792">(
    "1024x1024"
  );
  const [generating, setGenerating] = useState(false);
  const [result, setResult] = useState<ImageGeneration | null>(null);
  const [history, setHistory] = useState<ImageGeneration[]>([]);
  
  useEffect(() => {
    loadHistory();
  }, [userId]);
  
  const loadHistory = async () => {
    const { images } = await getImageHistory(userId);
    setHistory(images);
  };
  
  const handleGenerate = async () => {
    if (!prompt.trim()) return;
    
    setGenerating(true);
    try {
      const result = await generateImage({
        prompt,
        userId,
        size,
        model: "gpt-image-1",
      });
      
      setResult(result);
      await loadHistory();
    } catch (err) {
      alert(err instanceof Error ? err.message : "Generation failed");
    } finally {
      setGenerating(false);
    }
  };
  
  return (
    <div className="image-generator">
      <h2>🎨 Image Generator</h2>
      
      <div className="generator-form">
        <textarea
          value={prompt}
          onChange={(e) => setPrompt(e.target.value)}
          placeholder="Describe the image you want to generate..."
          rows={4}
        />
        
        <div className="size-selector">
          <label>Size:</label>
          <select value={size} onChange={(e) => setSize(e.target.value as any)}>
            <option value="1024x1024">Square (1024×1024)</option>
            <option value="1792x1024">Landscape (1792×1024)</option>
            <option value="1024x1792">Portrait (1024×1792)</option>
          </select>
        </div>
        
        <button onClick={handleGenerate} disabled={generating || !prompt.trim()}>
          {generating ? "Generating..." : "Generate Image"}
        </button>
      </div>
      
      {result && (
        <div className="generated-image">
          <h3>Generated Image</h3>
          <img src={result.imageUrl} alt={result.prompt} />
          <p className="cost">Cost: ${result.cost.toFixed(4)}</p>
          <a href={result.imageUrl} download>
            Download
          </a>
        </div>
      )}
      
      {history.length > 0 && (
        <div className="image-history">
          <h3>Recent Generations</h3>
          <div className="image-grid">
            {history.map((img, idx) => (
              <div key={idx} className="history-item">
                <img src={img.imageUrl} alt={img.prompt} />
                <p className="prompt">{img.prompt}</p>
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
};
```

#### 5.2 Create API functions

**Add to `api/images.ts`:**
```typescript
import { ImageGeneration } from "../types";

export async function generateImage(params: {
  prompt: string;
  userId: string;
  size: string;
  model: string;
}): Promise<ImageGeneration> {
  const response = await fetch("/images/generate", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(params),
  });
  
  if (!response.ok) {
    const error = await response.json();
    throw new Error(error.error || "Generation failed");
  }
  
  return response.json();
}

export async function getImageHistory(
  userId: string
): Promise<{ images: ImageGeneration[] }> {
  const response = await fetch(
    `/images/history?userId=${encodeURIComponent(userId)}`
  );
  
  if (!response.ok) {
    throw new Error("Failed to load history");
  }
  
  return response.json();
}
```

---

### Phase 6: Structured Output (Optional)

#### 6.1 Create `StructuredQuery.tsx`

```typescript
import React, { useState } from "react";

interface StructuredQueryProps {
  userId: string;
  modelId: string;
}

export const StructuredQuery: React.FC<StructuredQueryProps> = ({
  userId,
  modelId,
}) => {
  const [prompt, setPrompt] = useState("");
  const [schema, setSchema] = useState("data_extraction"); // preset
  const [result, setResult] = useState<any>(null);
  
  const presetSchemas = {
    data_extraction: {
      name: "DataExtraction",
      schema: {
        type: "object",
        properties: {
          entities: {
            type: "array",
            items: {
              type: "object",
              properties: {
                name: { type: "string" },
                type: { type: "string" },
                value: { type: "string" },
              },
              required: ["name", "type", "value"],
            },
          },
          summary: { type: "string" },
        },
        required: ["entities", "summary"],
      },
    },
  };
  
  const handleQuery = async () => {
    const response = await fetch("/prompt/structured", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        prompt,
        userId,
        modelId,
        schema: presetSchemas[schema],
      }),
    });
    
    const data = await response.json();
    setResult(data.result);
  };
  
  return (
    <div className="structured-query">
      <h3>📋 Structured Data Extraction</h3>
      <textarea
        value={prompt}
        onChange={(e) => setPrompt(e.target.value)}
        placeholder="Enter text to extract structured data from..."
      />
      <button onClick={handleQuery}>Extract</button>
      
      {result && (
        <pre className="result">{JSON.stringify(result, null, 2)}</pre>
      )}
    </div>
  );
};
```

---

## API Contracts

### Updated `/prompt` Endpoint

**Request:**
```json
{
  "message": {
    "id": "uuid",
    "content": "string",
    "role": "user",
    "createdAt": 1234567890
  },
  "modelId": "gpt-5.2",
  "userId": "user-hash",
  "chatId": "chat-uuid",
  "context": "optional-string",
  "tools": [
    {
      "type": "web_search",
      "options": {
        "recencyDays": 30,
        "maxResults": 5
      }
    }
  ],
  "attachmentIds": ["file-abc123"],
  "images": [
    {
      "url": "https://...",
      "detail": "auto"
    }
  ],
  "responseFormat": {
    "type": "json_schema",
    "jsonSchema": {
      "name": "MySchema",
      "schema": { ... }
    }
  }
}
```

**Response (NDJSON stream):**
```json
{"piiParameters": {...}, "assistantMessageId": "uuid", "jobId": "uuid", "requestId": "uuid"}
{"toolCall": {"type": "web_search", "status": "started", "query": "..."}}
{"toolCall": {"type": "web_search", "status": "completed", "results": [...]}}
{"w": ["word", "array"]}
{"fileSearch": {"status": "found", "citations": [...]}}
{"complete": true, "limitReached": false}
```

### New File Endpoints

**`POST /files/upload`**
```
Content-Type: multipart/form-data

file: <binary>
userId: string
purpose: "file_search"
```

Response:
```json
{
  "fileId": "file-abc123",
  "filename": "document.pdf",
  "sizeBytes": 12345,
  "uploadTime": 1234567890
}
```

**`GET /files?userId=xxx`**

Response:
```json
{
  "files": [
    {
      "fileId": "file-abc123",
      "filename": "document.pdf",
      "uploadTime": 1234567890,
      "sizeBytes": 12345,
      "purpose": "file_search",
      "mimeType": "application/pdf"
    }
  ],
  "totalSizeBytes": 12345
}
```

**`DELETE /files/<fileId>`**
```json
{
  "userId": "user-hash"
}
```

Response: `204 No Content`

### New Image Endpoints

**`POST /images/generate`**
```json
{
  "prompt": "A cozy reading nook",
  "userId": "user-hash",
  "size": "1024x1024",
  "model": "gpt-image-1"
}
```

Response:
```json
{
  "imageUrl": "https://...",
  "cost": 0.040,
  "createdAt": 1234567890
}
```

**`GET /images/history?userId=xxx`**

Response:
```json
{
  "images": [
    {
      "imageUrl": "https://...",
      "prompt": "...",
      "size": "1024x1024",
      "cost": 0.040,
      "createdAt": 1234567890
    }
  ]
}
```

### Structured Output Endpoint

**`POST /prompt/structured`**
```json
{
  "prompt": "Extract key information from this text: ...",
  "userId": "user-hash",
  "modelId": "gpt-5.2",
  "schema": {
    "name": "DataExtraction",
    "schema": {
      "type": "object",
      "properties": {
        "entities": { "type": "array", ... },
        "summary": { "type": "string" }
      },
      "required": ["entities", "summary"]
    }
  }
}
```

Response:
```json
{
  "result": {
    "entities": [...],
    "summary": "..."
  },
  "cost": 0.002
}
```

---

## Migration Guide

### For Backend Developers

1. **Week 1:**
   - Update `models.py` with capabilities
   - Add new type definitions to `data_structures.py`
   - Modify `stream_ai_response()` to accept tools/attachments
   - Update `/prompt` endpoint to parse new parameters
   - Deploy and test with Postman

2. **Week 2:**
   - Create `file_manager.py`
   - Add file upload/list/delete endpoints
   - Test file upload flow end-to-end

3. **Week 3:**
   - Update vision token counting
   - Modify message building for multimodal
   - Test with image inputs

4. **Week 4:**
   - Create `image_functions.py`
   - Add image generation endpoints
   - Create `schemas.py` and structured output endpoint

### For Frontend Developers

1. **Week 1 (After backend deploys web search):**
   - Update type definitions
   - Add `WebSearchToggle` component
   - Update stream handler for tool events
   - Add citations display
   - **Estimated: 4-6 hours**

2. **Week 2 (After backend adds file endpoints):**
   - Create file upload component
   - Create file list with checkbox selection
   - Add file management to sidebar
   - Update prompt sending to include attachments
   - **Estimated: 1-2 days**

3. **Week 3 (After vision support):**
   - Create image upload component for chat
   - Update message display to show images
   - Add image preview and removal
   - **Estimated: 4-6 hours**

4. **Week 4 (After image generation):**
   - Create image generator page/modal
   - Add image history display
   - Create API client functions
   - **Estimated: 1 day**

### Backward Compatibility

All new features are **100% backward compatible**:

- ✅ Existing `/prompt` calls work unchanged
- ✅ New fields are optional
- ✅ Old frontends work with new backend
- ✅ No breaking changes to response format (only additions)

---

## Testing Checklist

### Backend Testing

#### Web Search
- [ ] Web search toggle in request enables tool
- [ ] Tool events emitted during streaming
- [ ] Results returned with citations
- [ ] Cost tracking for web searches
- [ ] Model validation (only supported models)
- [ ] Error handling for failed searches

#### File Management
- [ ] File upload validates size/type
- [ ] Files saved to OpenAI and IPFS
- [ ] User can list their files
- [ ] File deletion works (OpenAI + IPFS)
- [ ] Attachment verification in `/prompt`
- [ ] File search results streamed correctly

#### Vision
- [ ] Images accepted in request
- [ ] Multimodal message format correct
- [ ] Token counting includes image tokens
- [ ] Cost tracking accurate for vision
- [ ] Model capabilities validated

#### Image Generation
- [ ] Images generate successfully
- [ ] Cost tracked correctly
- [ ] History saved to IPFS
- [ ] Size validation works
- [ ] User limits enforced

#### Structured Output
- [ ] Schema validation works
- [ ] JSON parsing successful
- [ ] Output matches schema
- [ ] Error handling for invalid JSON

### Frontend Testing

#### Web Search
- [ ] Toggle button works
- [ ] Cost badge shows when enabled
- [ ] "Searching..." indicator appears
- [ ] Citations display correctly
- [ ] Links open in new tab

#### File Management
- [ ] File upload button works
- [ ] Progress indicator shows
- [ ] File list updates after upload
- [ ] Checkbox selection works
- [ ] Selected files shown in UI
- [ ] Delete confirmation works
- [ ] File size formatting correct

#### Vision
- [ ] Image upload button accessible
- [ ] Multiple images can be added
- [ ] Image previews show correctly
- [ ] Remove image button works
- [ ] Images sent in request
- [ ] Images cleared after sending

#### Image Generation
- [ ] Generator form accessible
- [ ] Size selector works
- [ ] Generate button disabled when empty
- [ ] Loading state shows
- [ ] Generated image displays
- [ ] Download link works
- [ ] History loads correctly
- [ ] Grid layout responsive

### Integration Testing

- [ ] Web search + regular chat works
- [ ] Multiple files attached to query
- [ ] Images + text in same message
- [ ] Cost tracking across features
- [ ] Limit enforcement mid-generation
- [ ] Error recovery and retry

### Load Testing

- [ ] Multiple concurrent uploads
- [ ] Streaming with tools under load
- [ ] File search performance
- [ ] Image generation queue

---

## Rollout Strategy

### Phase 1: Internal Testing (Week 1)
- Deploy to staging environment
- Test with internal users
- Monitor error rates and costs
- Fix critical bugs

### Phase 2: Limited Beta (Week 2-3)
- Enable for Pro tier users only
- Collect feedback
- Monitor usage patterns
- Tune rate limits and costs

### Phase 3: General Release (Week 4)
- Roll out to all tiers (with tier restrictions)
- Update documentation
- Announce new features
- Monitor closely for issues

### Feature Flags (Recommended)

Add environment variables to control features:
```bash
ENABLE_WEB_SEARCH=1
ENABLE_FILE_SEARCH=1
ENABLE_VISION=1
ENABLE_IMAGE_GEN=1
ENABLE_STRUCTURED_OUTPUT=1
```

This allows quick disable if issues arise.

---

## Estimated Effort

### Backend Development
- **Phase 1 (Infrastructure):** 1 day
- **Phase 2 (Web Search):** 2 days
- **Phase 3 (File Management):** 3 days
- **Phase 4 (Vision):** 1 day
- **Phase 5 (Image Gen):** 2 days
- **Phase 6 (Structured Output):** 1 day
- **Testing & Bug Fixes:** 2 days

**Total Backend: ~12 days**

### Frontend Development
- **Type Definitions:** 2 hours
- **Web Search UI:** 4 hours
- **File Management UI:** 12 hours
- **Vision UI:** 6 hours
- **Image Generator:** 8 hours
- **Testing & Polish:** 6 hours

**Total Frontend: ~5 days**

### Combined Timeline
- **Optimistic:** 3 weeks (parallel work)
- **Realistic:** 4-5 weeks (sequential with testing)
- **Conservative:** 6 weeks (full testing + polish)

---

## Success Metrics

Track these KPIs after launch:

1. **Adoption Rates:**
   - % of queries using web search
   - % of users uploading files
   - Images generated per user
   - Vision queries per day

2. **Cost Metrics:**
   - Average cost per feature
   - Total spend by tier
   - Cost overruns or errors

3. **Performance:**
   - File upload success rate
   - Image generation latency
   - Web search failure rate

4. **User Satisfaction:**
   - Feature usage retention
   - Support tickets related to features
   - User feedback scores

---

## Support & Documentation

After implementation:

1. **Update README.md** with new features
2. **Create user guide** for each feature
3. **Add API documentation** for developers
4. **Record demo videos** showing features
5. **Update pricing page** with feature costs
6. **Add FAQ section** for common questions

---

**This completes the comprehensive implementation guide for adding Responses API features to your server!**

Next steps:
1. Review and approve this plan
2. Set up feature flags
3. Begin Phase 1 (infrastructure)
4. Coordinate frontend/backend work
5. Deploy incrementally with testing
