# OpenAI PDF Upload Fix

## Problem
When uploading PDFs to OpenAI (gpt-5/gpt-5.1/gpt-5-pro), the API was rejecting requests with error:
```
Missing required parameter: 'input[1].content[1]'
```

## Root Cause
The OpenAI PDF conversion logic in `ai_functions.py` was using an **incorrect format** for the file object:

### ❌ Issue (Before)
When PDFs had empty/invalid base64 data, nothing was appended to the content array, creating gaps that caused OpenAI to reject the request.

### ✅ Fix Applied
- Keep the correct OpenAI format: `{"type": "input_file", "file_data": "data:application/pdf;base64,..."}`
- Added error handling to log and skip invalid PDFs instead of silently creating gaps
- Added debug logging to show the exact content structure being sent to OpenAI

## Changes Made

### 1. Added Error Handling for Invalid PDFs (`ai_functions.py`)
- Added `else` clause to handle PDFs with empty/invalid base64 data
- These PDFs are now logged and skipped instead of silently creating gaps in the content array
- Maintains the correct OpenAI format: `{"type": "input_file", "file_data": "..."}`

### 2. Enhanced Logging
- Added logging when PDFs are skipped due to invalid/empty base64 data
- Added debug logging showing the full structure of `openai_content` before sending to API
- Tracks both `pdf_count` (successful) and `pdf_skipped` (failed) conversions

### 3. Updated Documentation (`FRONTEND_API_GUIDE.md`)
- Updated PDF support table to show OpenAI as ✅ **Native** (was ❌ Not yet)
- Added `gpt-5`, `gpt-5.1`, and `gpt-5-pro` to the `modelId` type definition
- Added OpenAI PDF handling notes to Important Notes section
- Updated recommendation to include GPT-5 models alongside Claude and Gemini

## Why This Only Affected OpenAI

Other providers handled PDF conversion differently:

- **Anthropic**: Always prepends text content first, so even if PDFs are skipped, array structure remains valid
- **Gemini**: Inserts combined text at position 0, ensuring valid structure
- **xAI**: Converts PDFs to JPEG images in a separate code path
- **OpenAI**: Iterates parts sequentially with strict validation, so malformed structures are immediately rejected

## Testing
To test the fix, upload a PDF to an OpenAI model (gpt-5, gpt-5.1, or gpt-5-pro) and verify:
1. The request succeeds without "Missing required parameter" errors
2. Debug logs show `openai_content_structure` with proper file objects
3. The AI model can analyze the PDF content correctly

## Server-Side PII Redaction
As always, all PDFs are automatically redacted for PII using Presidio before being sent to any AI model, including OpenAI. This is enforced server-side for security.
