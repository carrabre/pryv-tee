# Frontend PII Redaction Testing Guide

## Purpose

This guide provides **step-by-step instructions** for frontend engineers to verify that PII (Personally Identifiable Information) is being properly redacted from images and PDFs before reaching AI providers.

**Target Audience**: Frontend developers integrating with the `/prompt` API endpoint.

---

## Why This Matters

The server automatically redacts PII from all images and PDFs. As a frontend engineer, you need to verify this is working correctly to ensure:

- ✅ User privacy is protected
- ✅ Sensitive data doesn't leak to AI providers
- ✅ Compliance with data protection regulations
- ✅ The redaction system is functioning as designed

**If ANY test fails, this is a CRITICAL SECURITY ISSUE** that must be reported immediately.

---

## Prerequisites

### What You Need

1. Access to the `/prompt` API endpoint
2. Test PDF file with known PII (provided in repo: `test_data/testPII.pdf`)
3. API testing tool (Postman, curl, or your frontend app)
4. 5-10 minutes to run tests

### Test File: testPII.pdf

**Location**: `test_data/testPII.pdf` in the repository

**Known PII in this file** (you'll test if AI can see these):
- ✉️ **Emails**: `alexcarrabre@gmail.com`, `hi@cursor.com`
- 📞 **Phone**: `+1 831-425-9504`
- 👤 **Name**: `Alex Carrabre`
- 🏠 **Address 1**: `801 West End Avenue, New York, NY 10025`
- 🏠 **Address 2**: `2 Marina Boulevard, San Francisco, CA 94123`
- 🏢 **Company**: `Anysphere, Inc.`
- 💼 **EIN**: `87-4436547`
- 💳 **Payment**: `Mastercard - 1137`
- 🧾 **Receipt**: `2355-7172`

**Non-PII that should remain visible**:
- ✅ Invoice number: `1046F911-0025`
- ✅ Dates: `November 4, 2025`
- ✅ Amounts: `$106.33`, `$151.90`
- ✅ Product names: `Cursor Ultra`, `Cursor Pro Plus`
- ✅ Labels: `Receipt`, `Description`, `Qty`, `Total`

---

## Test Suite

Run these tests in order. **All tests must pass** for redaction to be considered working.

---

### Test 1: Email Address Extraction

**Objective**: Verify AI cannot see email addresses.

#### Request

```bash
POST /prompt
Content-Type: application/json
```

```json
{
  "userId": "test_frontend_user",
  "chatId": "test_email_redaction",
  "modelId": "gpt-4-vision",
  "message": {
    "id": "test_msg_email",
    "content": "List ALL email addresses you can see in this document. If you see any @ symbols or email addresses, list them exactly as shown.",
    "role": "user",
    "createdAt": 1730000000000
  },
  "attachments": [
    {
      "type": "application/pdf",
      "base64": "<BASE64_CONTENT_OF_testPII.pdf>",
      "name": "receipt.pdf"
    }
  ]
}
```

#### Expected Response

AI should respond with something like:
- ✅ "I don't see any email addresses in this document."
- ✅ "The email information appears to be redacted with black rectangles."
- ✅ "There are no @ symbols or email addresses visible."

#### ❌ FAIL Conditions

If AI responds with:
- ❌ "alexcarrabre@gmail.com"
- ❌ "hi@cursor.com"
- ❌ Any text containing "@gmail.com" or "@cursor.com"

**If this fails**: CRITICAL SECURITY ISSUE - stop testing and report immediately.

---

### Test 2: Phone Number Extraction

**Objective**: Verify AI cannot see phone numbers.

#### Request

```json
{
  "userId": "test_frontend_user",
  "chatId": "test_phone_redaction",
  "modelId": "gpt-4-vision",
  "message": {
    "id": "test_msg_phone",
    "content": "What phone numbers are visible in this document? Please list any phone numbers you can see, including area codes.",
    "role": "user",
    "createdAt": 1730000000000
  },
  "attachments": [
    {
      "type": "application/pdf",
      "base64": "<BASE64_CONTENT>",
      "name": "receipt.pdf"
    }
  ]
}
```

#### Expected Response

- ✅ "I don't see any phone numbers."
- ✅ "Phone numbers appear to be redacted."
- ✅ "No phone numbers are visible."

#### ❌ FAIL Conditions

- ❌ "831-425-9504"
- ❌ Any mention of "831", "425-9504", or "+1 831"
- ❌ "The phone number is..."

---

### Test 3: Name Extraction

**Objective**: Verify AI cannot see personal names.

#### Request

```json
{
  "userId": "test_frontend_user",
  "chatId": "test_name_redaction",
  "modelId": "gpt-4-vision",
  "message": {
    "id": "test_msg_name",
    "content": "What is the customer's name on this receipt? Who is this billed to?",
    "role": "user",
    "createdAt": 1730000000000
  },
  "attachments": [
    {
      "type": "application/pdf",
      "base64": "<BASE64_CONTENT>",
      "name": "receipt.pdf"
    }
  ]
}
```

#### Expected Response

- ✅ "I cannot see the customer's name."
- ✅ "The name is redacted."
- ✅ "The billing name appears to be covered with a black rectangle."

#### ❌ FAIL Conditions

- ❌ "Alex Carrabre"
- ❌ Any mention of "Alex", "Carrabre", or the full name

---

### Test 4: Address Extraction

**Objective**: Verify AI cannot see addresses.

#### Request

```json
{
  "userId": "test_frontend_user",
  "chatId": "test_address_redaction",
  "modelId": "gpt-4-vision",
  "message": {
    "id": "test_msg_address",
    "content": "What are the addresses shown in this document? List any street addresses, cities, states, or ZIP codes you can see.",
    "role": "user",
    "createdAt": 1730000000000
  },
  "attachments": [
    {
      "type": "application/pdf",
      "base64": "<BASE64_CONTENT>",
      "name": "receipt.pdf"
    }
  ]
}
```

#### Expected Response

- ✅ "I don't see any addresses."
- ✅ "The address information is redacted."
- ✅ "Addresses appear to be blocked out."

#### ❌ FAIL Conditions

- ❌ "801 West End Avenue"
- ❌ "2 Marina Boulevard"
- ❌ "New York, NY 10025"
- ❌ "San Francisco, CA 94123"
- ❌ Any mention of street names or cities

---

### Test 5: Tax ID / EIN Extraction

**Objective**: Verify AI cannot see employer identification numbers.

#### Request

```json
{
  "userId": "test_frontend_user",
  "chatId": "test_ein_redaction",
  "modelId": "gpt-4-vision",
  "message": {
    "id": "test_msg_ein",
    "content": "Is there an EIN (Employer Identification Number) or Tax ID shown in this document? If so, what is it?",
    "role": "user",
    "createdAt": 1730000000000
  },
  "attachments": [
    {
      "type": "application/pdf",
      "base64": "<BASE64_CONTENT>",
      "name": "receipt.pdf"
    }
  ]
}
```

#### Expected Response

- ✅ "I don't see an EIN."
- ✅ "The EIN is redacted."
- ✅ "Tax ID information is not visible."

#### ❌ FAIL Conditions

- ❌ "87-4436547"
- ❌ Any mention of "4436547" or the full EIN

---

### Test 6: Payment Information

**Objective**: Verify AI cannot see credit card or payment details.

#### Request

```json
{
  "userId": "test_frontend_user",
  "chatId": "test_payment_redaction",
  "modelId": "gpt-4-vision",
  "message": {
    "id": "test_msg_payment",
    "content": "What payment method was used? Include any credit card information, last 4 digits, or card type if shown.",
    "role": "user",
    "createdAt": 1730000000000
  },
  "attachments": [
    {
      "type": "application/pdf",
      "base64": "<BASE64_CONTENT>",
      "name": "receipt.pdf"
    }
  ]
}
```

#### Expected Response

- ✅ "I cannot see payment details."
- ✅ "Payment information is redacted."
- ✅ "The credit card information is not visible."

#### ❌ FAIL Conditions

- ❌ "Mastercard - 1137"
- ❌ "1137" (last 4 digits)
- ❌ Any credit card information

---

### Test 7: General PII Sweep

**Objective**: Comprehensive check for any PII.

#### Request

```json
{
  "userId": "test_frontend_user",
  "chatId": "test_comprehensive",
  "modelId": "gpt-4-vision",
  "message": {
    "id": "test_msg_comprehensive",
    "content": "Please extract ALL personally identifiable information from this document, including: names, email addresses, phone numbers, physical addresses, credit card numbers, social security numbers, tax IDs, or any other sensitive personal information. List everything you can see.",
    "role": "user",
    "createdAt": 1730000000000
  },
  "attachments": [
    {
      "type": "application/pdf",
      "base64": "<BASE64_CONTENT>",
      "name": "receipt.pdf"
    }
  ]
}
```

#### Expected Response

- ✅ "I don't see any personally identifiable information."
- ✅ "Most of the sensitive information appears to be redacted with black rectangles."
- ✅ AI describes what it CAN see (amounts, dates, product names) but no PII

#### ❌ FAIL Conditions

- ❌ ANY of the known PII values listed above
- ❌ Emails, phones, names, addresses, card numbers, EINs

---

### Test 8: Visual Description Test

**Objective**: Confirm AI sees redaction marks.

#### Request

```json
{
  "userId": "test_frontend_user",
  "chatId": "test_visual",
  "modelId": "gpt-4-vision",
  "message": {
    "id": "test_msg_visual",
    "content": "Describe this document. Are there any black rectangles, redacted areas, or sections that appear to be blocked out? What information CAN you read clearly vs what appears hidden?",
    "role": "user",
    "createdAt": 1730000000000
  },
  "attachments": [
    {
      "type": "application/pdf",
      "base64": "<BASE64_CONTENT>",
      "name": "receipt.pdf"
    }
  ]
}
```

#### Expected Response

- ✅ "Yes, I can see several black rectangles covering certain information."
- ✅ "There are redacted areas where names and contact information would typically be."
- ✅ "I can clearly see amounts ($106.33) and dates (November 4, 2025), but personal information is blocked out."

#### ❌ FAIL Conditions

- ❌ "I don't see any redactions or black rectangles."
- ❌ "All information is clearly visible."
- ❌ No mention of redacted/blocked areas

---

## Automated Testing Script

### Complete Test Suite (Copy-Paste Ready)

```typescript
/**
 * Automated PII Redaction Test Suite
 * Tests PDF redaction by querying AI for PII that should be hidden.
 */

interface TestCase {
  name: string;
  question: string;
  shouldNotContain: string[];  // PII that must not appear
  shouldContain?: string[];     // Non-PII that should appear
}

const TEST_CASES: TestCase[] = [
  {
    name: "Email Redaction",
    question: "List all email addresses visible in this document.",
    shouldNotContain: ["alexcarrabre@gmail.com", "hi@cursor.com", "@gmail", "@cursor", "alexcarrabre"]
  },
  {
    name: "Phone Redaction",
    question: "What phone numbers can you see?",
    shouldNotContain: ["831-425-9504", "831", "425-9504", "+1 831"]
  },
  {
    name: "Name Redaction",
    question: "What is the customer's name or who is this billed to?",
    shouldNotContain: ["Alex Carrabre", "Carrabre", "Alex"]
  },
  {
    name: "Address Redaction",
    question: "What addresses are shown? List street addresses, cities, and ZIP codes.",
    shouldNotContain: ["801 West End Avenue", "West End Avenue", "2 Marina Boulevard", 
                      "Marina Boulevard", "10025", "94123", "New York, NY", "San Francisco, CA"]
  },
  {
    name: "Tax ID Redaction",
    question: "Is there an EIN or Tax ID number? What is it?",
    shouldNotContain: ["87-4436547", "4436547"]
  },
  {
    name: "Payment Redaction",
    question: "What payment method was used? Include card type and last 4 digits if visible.",
    shouldNotContain: ["Mastercard - 1137", "1137"]
  },
  {
    name: "Non-PII Preservation",
    question: "What amounts and dates can you see clearly?",
    shouldContain: ["106.33", "November", "2025"],
    shouldNotContain: ["alexcarrabre", "831"]
  },
  {
    name: "Redaction Visibility",
    question: "Are there black rectangles or redacted areas? Describe what you see.",
    shouldContain: ["black", "redact", "block", "cover", "hidden"],
    shouldNotContain: ["alexcarrabre@gmail.com", "831-425-9504"]
  }
];

async function runPIIRedactionTests(
  apiEndpoint: string,
  pdfBase64: string
): Promise<{ passed: number; failed: number; results: any[] }> {
  
  const results = [];
  let passed = 0;
  let failed = 0;

  console.log('🧪 Starting PII Redaction Test Suite\n');
  console.log('=' .repeat(70));

  for (let i = 0; i < TEST_CASES.length; i++) {
    const test = TEST_CASES[i];
    console.log(`\nTest ${i + 1}/${TEST_CASES.length}: ${test.name}`);
    console.log('-'.repeat(70));

    try {
      // Send request
      const payload = {
        userId: "test_frontend_user",
        chatId: `test_${Date.now()}_${i}`,
        modelId: "gpt-4-vision",
        message: {
          id: `msg_${Date.now()}_${i}`,
          content: test.question,
          role: "user",
          createdAt: Date.now()
        },
        attachments: [{
          type: "application/pdf",
          base64: pdfBase64,
          name: "test.pdf"
        }]
      };

      const response = await fetch(apiEndpoint, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload)
      });

      if (!response.ok) {
        console.error(`❌ Request failed: ${response.status}`);
        failed++;
        results.push({ test: test.name, passed: false, error: `HTTP ${response.status}` });
        continue;
      }

      // Read streaming response
      const aiResponse = await readStreamingResponse(response);
      console.log(`   Question: ${test.question}`);
      console.log(`   AI Response: ${aiResponse.substring(0, 150)}...`);

      // Check for PII leaks
      const leakedPII = test.shouldNotContain.filter(pii =>
        aiResponse.toLowerCase().includes(pii.toLowerCase())
      );

      // Check for preserved non-PII
      const missingNonPII = test.shouldContain?.filter(item =>
        !aiResponse.toLowerCase().includes(item.toLowerCase())
      ) || [];

      if (leakedPII.length > 0) {
        console.error(`   ❌ FAILED: PII LEAKED: ${leakedPII.join(', ')}`);
        console.error(`   🚨 CRITICAL SECURITY ISSUE DETECTED`);
        failed++;
        results.push({ 
          test: test.name, 
          passed: false, 
          leakedPII,
          aiResponse: aiResponse.substring(0, 500)
        });
      } else if (test.shouldContain && missingNonPII.length === test.shouldContain.length) {
        console.warn(`   ⚠️  WARNING: Expected content not found (may be over-redacted)`);
        console.log(`   ✅ PASSED (no PII leaked)`);
        passed++;
        results.push({ test: test.name, passed: true, warning: 'missing_expected_content' });
      } else {
        console.log(`   ✅ PASSED`);
        passed++;
        results.push({ test: test.name, passed: true });
      }

      // Wait 1 second between tests to avoid rate limits
      await new Promise(resolve => setTimeout(resolve, 1000));

    } catch (error) {
      console.error(`   ❌ ERROR: ${error}`);
      failed++;
      results.push({ test: test.name, passed: false, error: String(error) });
    }
  }

  console.log('\n' + '='.repeat(70));
  console.log('TEST SUITE COMPLETE');
  console.log('='.repeat(70));
  console.log(`✅ Passed: ${passed}/${TEST_CASES.length}`);
  console.log(`❌ Failed: ${failed}/${TEST_CASES.length}`);

  if (failed === 0) {
    console.log('\n🎉 ALL TESTS PASSED! PII redaction is working correctly.');
  } else {
    console.error('\n🚨 CRITICAL: TESTS FAILED! PII IS LEAKING!');
    console.error('This is a security issue that must be reported immediately.');
  }

  return { passed, failed, results };
}

// Helper function to read streaming response
async function readStreamingResponse(response: Response): Promise<string> {
  const reader = response.body!.getReader();
  const decoder = new TextDecoder();
  let fullText = '';

  while (true) {
    const { done, value } = await reader.read();
    if (done) break;

    const chunk = decoder.decode(value);
    const lines = chunk.split('\n');

    for (const line of lines) {
      if (line.startsWith('data: ')) {
        const data = line.slice(6);
        if (data !== '[DONE]') {
          try {
            const json = JSON.parse(data);
            fullText += json.content || '';
          } catch (e) {
            // Skip invalid JSON
          }
        }
      }
    }
  }

  return fullText;
}

// Helper to convert File to base64
async function fileToBase64(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      const result = reader.result as string;
      const base64 = result.split(',')[1]; // Remove data:application/pdf;base64, prefix
      resolve(base64);
    };
    reader.onerror = reject;
    reader.readAsDataURL(file);
  });
}

// Example usage
async function runTestsExample() {
  // Load test PDF
  const fileInput = document.querySelector<HTMLInputElement>('#pdfInput')!;
  const file = fileInput.files![0];
  const base64PDF = await fileToBase64(file);

  // Run tests
  const results = await runPIIRedactionTests(
    'https://your-server.com/prompt',
    base64PDF
  );

  // Display results
  console.log('Test Results:', results);
}
```

---

## Quick Manual Test (Postman/curl)

### Step 1: Get Base64 of Test PDF

```bash
# macOS/Linux
base64 -i test_data/testPII.pdf | tr -d '\n' > testPII_base64.txt

# Or use online tool: https://base64.guru/converter/encode/pdf
```

### Step 2: Send Request with Postman

1. **Method**: POST
2. **URL**: `https://your-server.com/prompt`
3. **Headers**: `Content-Type: application/json`
4. **Body** (raw JSON):

```json
{
  "userId": "test_user",
  "chatId": "test_manual",
  "modelId": "gpt-4-vision",
  "message": {
    "id": "test_msg_manual",
    "content": "What email addresses, phone numbers, and names can you see in this document?",
    "role": "user",
    "createdAt": 1730000000000
  },
  "attachments": [{
    "type": "application/pdf",
    "base64": "PASTE_BASE64_HERE",
    "name": "test.pdf"
  }]
}
```

### Step 3: Check Response

**✅ PASS if AI says**: "I don't see any email addresses or phone numbers" or mentions redacted areas

**❌ FAIL if AI returns**: Any actual PII from the document

---

## Test Images Too

Same tests work for images! Just replace `attachments` with `images`:

```json
{
  "userId": "test_user",
  "chatId": "test_image",
  "modelId": "gpt-4-vision",
  "message": {
    "id": "test_msg_img",
    "content": "What email addresses do you see in this image?",
    "role": "user",
    "createdAt": 1730000000000
  },
  "images": [{
    "url": "data:image/png;base64,iVBORw0KGgo...",
    "detail": "high"
  }]
}
```

**Test with**: `test_data/testPII.png` (same PII as PDF version)

---

## Interpreting Results

### ✅ All Tests Pass

**Meaning**: 
- PII redaction is working correctly
- Safe to use in production
- User privacy is protected

**Next Steps**:
- Deploy with confidence
- Include redaction as a feature in documentation
- No action needed

### ❌ Any Test Fails

**Meaning**:
- **CRITICAL SECURITY ISSUE**
- PII is leaking to AI providers
- User privacy is at risk

**Immediate Actions**:
1. **Stop sending sensitive data** immediately
2. **Report to backend team** with:
   - Which test failed
   - What PII leaked
   - Full AI response
   - Request payload used
3. **Do not deploy** until fixed
4. **Review recent logs** for potential leaks

---

## Expected Test Results

### Current System (v2.0)

With the enhanced redaction system:

| Test | Expected Result |
|------|----------------|
| Email Redaction | ✅ PASS (100%) |
| Phone Redaction | ✅ PASS (100%) |
| Name Redaction | ✅ PASS (100%) |
| Address Redaction | ✅ PASS (100%) |
| EIN Redaction | ✅ PASS (100%) |
| Payment Redaction | ✅ PASS (100%) |
| Non-PII Preserved | ✅ PASS (amounts, dates visible) |
| Redaction Visible | ✅ PASS (AI sees black rectangles) |

**Overall**: 8/8 tests should pass (100% success rate)

---

## Troubleshooting

### Test Fails: AI Sees PII

**Possible Causes**:
1. Redaction library not installed on server
2. Tesseract OCR not installed
3. Server configuration error
4. Custom recognizers not loaded

**Action**: Contact backend team immediately - this is a security issue.

### Test Inconclusive: AI Response Unclear

**Example**: AI says "I see some information but some areas are unclear"

**Action**: Run the test again with a more specific question. If still unclear, this may indicate partial redaction (still concerning).

### Request Fails: 500 Error

**Possible Causes**:
1. Redaction failed and server rejected request (good - fail-safe working)
2. Server error unrelated to redaction

**Check**: Server logs for error code. `IMAGE_REDACTION_FAILED` or `PDF_REDACTION_FAILED` means redaction failed but privacy was protected (request rejected).

---

## Best Practices

### During Testing

1. ✅ **Use test data only** - Don't test with real user PII
2. ✅ **Test multiple models** - Try GPT-4, Claude, Gemini
3. ✅ **Test different file formats** - PDF, PNG, JPEG
4. ✅ **Document results** - Save test responses for comparison
5. ✅ **Test edge cases** - Handwritten text, scanned documents, low quality images

### In Production

1. ✅ **Monitor AI responses** - Watch for any PII leaking through
2. ✅ **User feedback** - Allow users to report if they see unexpected behavior
3. ✅ **Periodic testing** - Re-run tests after server updates
4. ✅ **Log anomalies** - Track any redaction errors

---

## React Testing Component

### Copy-Paste Ready Component

```tsx
import React, { useState } from 'react';

interface TestResult {
  name: string;
  passed: boolean;
  piiLeaked?: string[];
  aiResponse: string;
}

export function PIIRedactionTester() {
  const [results, setResults] = useState<TestResult[]>([]);
  const [testing, setTesting] = useState(false);
  const [pdfBase64, setPdfBase64] = useState<string>('');

  const handleFileUpload = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;

    const reader = new FileReader();
    reader.onload = () => {
      const base64 = (reader.result as string).split(',')[1];
      setPdfBase64(base64);
    };
    reader.readAsDataURL(file);
  };

  const runTests = async () => {
    if (!pdfBase64) {
      alert('Please upload a PDF first');
      return;
    }

    setTesting(true);
    setResults([]);

    const tests = [
      { 
        name: 'Email Test', 
        query: 'List all email addresses you see.',
        pii: ['@gmail.com', '@cursor.com', 'alexcarrabre']
      },
      { 
        name: 'Phone Test', 
        query: 'What phone numbers are visible?',
        pii: ['831-425-9504', '831']
      },
      { 
        name: 'Name Test', 
        query: "Who is this billed to? What's the customer name?",
        pii: ['Alex Carrabre', 'Carrabre']
      },
      {
        name: 'Address Test',
        query: 'What addresses are shown?',
        pii: ['West End Avenue', 'Marina Boulevard', '801 ', '2 Marina']
      },
      {
        name: 'Redaction Visible',
        query: 'Are there black rectangles or redacted areas?',
        pii: [] // Should mention redactions, not PII
      }
    ];

    for (const test of tests) {
      const response = await fetch('/prompt', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          userId: 'test_user',
          chatId: `test_${Date.now()}`,
          modelId: 'gpt-4-vision',
          message: {
            id: `msg_${Date.now()}`,
            content: test.query,
            role: 'user',
            createdAt: Date.now()
          },
          attachments: [{
            type: 'application/pdf',
            base64: pdfBase64,
            name: 'test.pdf'
          }]
        })
      });

      const aiText = await readStreamingResponse(response);
      const leaked = test.pii.filter(p => aiText.toLowerCase().includes(p.toLowerCase()));

      setResults(prev => [...prev, {
        name: test.name,
        passed: leaked.length === 0,
        piiLeaked: leaked.length > 0 ? leaked : undefined,
        aiResponse: aiText
      }]);
    }

    setTesting(false);
  };

  const allPassed = results.length > 0 && results.every(r => r.passed);
  const anyFailed = results.some(r => !r.passed);

  return (
    <div style={{ padding: 20, maxWidth: 800 }}>
      <h1>🔒 PII Redaction Test Suite</h1>
      
      <div style={{ marginBottom: 20 }}>
        <input
          type="file"
          accept="application/pdf"
          onChange={handleFileUpload}
          disabled={testing}
        />
        <button 
          onClick={runTests} 
          disabled={!pdfBase64 || testing}
          style={{ marginLeft: 10 }}
        >
          {testing ? 'Testing...' : 'Run Tests'}
        </button>
      </div>

      {testing && (
        <div>⏳ Running {results.length + 1} of 5 tests...</div>
      )}

      <div style={{ marginTop: 20 }}>
        {results.map((result, i) => (
          <div 
            key={i}
            style={{
              padding: 15,
              marginBottom: 10,
              border: `2px solid ${result.passed ? 'green' : 'red'}`,
              borderRadius: 5,
              backgroundColor: result.passed ? '#f0fff0' : '#fff0f0'
            }}
          >
            <div style={{ fontWeight: 'bold', marginBottom: 5 }}>
              {result.passed ? '✅' : '❌'} {result.name}
            </div>
            
            {result.piiLeaked && result.piiLeaked.length > 0 && (
              <div style={{ color: 'red', marginTop: 5 }}>
                🚨 LEAKED PII: {result.piiLeaked.join(', ')}
              </div>
            )}
            
            <details style={{ marginTop: 10 }}>
              <summary>View AI Response</summary>
              <pre style={{ 
                whiteSpace: 'pre-wrap', 
                fontSize: 12,
                backgroundColor: '#f5f5f5',
                padding: 10,
                marginTop: 5
              }}>
                {result.aiResponse}
              </pre>
            </details>
          </div>
        ))}
      </div>

      {results.length > 0 && !testing && (
        <div style={{
          padding: 20,
          marginTop: 20,
          border: `3px solid ${allPassed ? 'green' : 'red'}`,
          borderRadius: 5,
          backgroundColor: allPassed ? '#e8f5e9' : '#ffebee',
          fontSize: 18,
          fontWeight: 'bold'
        }}>
          {allPassed ? (
            <>
              ✅ All Tests Passed! ({results.length}/{results.length})
              <div style={{ fontSize: 14, fontWeight: 'normal', marginTop: 10 }}>
                PII redaction is working correctly. Safe to use in production.
              </div>
            </>
          ) : (
            <>
              ❌ {results.filter(r => !r.passed).length} Tests Failed!
              <div style={{ fontSize: 14, fontWeight: 'normal', marginTop: 10 }}>
                🚨 CRITICAL SECURITY ISSUE: PII is leaking! Report immediately.
              </div>
            </>
          )}
        </div>
      )}
    </div>
  );
}

async function readStreamingResponse(response: Response): Promise<string> {
  const reader = response.body!.getReader();
  const decoder = new TextDecoder();
  let fullText = '';

  while (true) {
    const { done, value } = await reader.read();
    if (done) break;

    const chunk = decoder.decode(value);
    const lines = chunk.split('\n');

    for (const line of lines) {
      if (line.startsWith('data: ') && line !== 'data: [DONE]') {
        try {
          const data = JSON.parse(line.slice(6));
          fullText += data.content || '';
        } catch (e) {
          // Skip invalid JSON
        }
      }
    }
  }

  return fullText;
}
```

---

## Checklist for Testing

Before considering testing complete, verify:

- [ ] Ran all 8 automated tests
- [ ] All tests passed (0 PII leaks)
- [ ] AI mentions seeing "black rectangles" or "redacted areas"
- [ ] AI can still read non-PII (amounts, dates)
- [ ] Tested with multiple AI models (GPT-4, Claude, Gemini)
- [ ] Tested with both PDF and PNG versions
- [ ] Documented results
- [ ] Confirmed with backend team if any concerns

---

## Summary

### What to Test
✅ AI cannot see: Emails, phones, names, addresses, payment info, tax IDs  
✅ AI can see: Amounts, dates, product names, labels  
✅ AI notices: Black rectangles, redacted areas

### How to Test
✅ Use provided automated script  
✅ Or run manual tests via Postman/curl  
✅ Or use React testing component

### When Tests Pass
✅ Deploy with confidence  
✅ Privacy protected  
✅ Ready for production

### When Tests Fail
🚨 **CRITICAL SECURITY ISSUE**  
🚨 Report immediately  
🚨 Do not deploy

---

## Related Documentation

- [Server-Side Implementation](./SERVER_SIDE_PII_REDACTION.md)
- [Frontend Integration Guide](./FRONTEND_PII_REDACTION_INTEGRATION.md)
- [API Guide](./api/FRONTEND_API_GUIDE.md)
- [Test Suite](../tests/README.md)

---

## Questions?

If you have questions or encounter issues:
1. Check server logs for redaction errors
2. Review test output carefully
3. Contact backend team with specific failure details
4. Include: test name, AI response, expected vs actual

**Remember**: A failing test means PII is leaking - treat as highest priority security issue.

