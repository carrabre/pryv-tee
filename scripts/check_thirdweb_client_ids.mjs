#!/usr/bin/env node

const [, , webArg, mobileArg] = process.argv;

const webClientId =
  webArg ||
  process.env.NEXT_PUBLIC_THIRDWEB_CLIENT_ID ||
  process.env.PRYV_WEB_THIRDWEB_CLIENT_ID ||
  '';
const mobileClientId =
  mobileArg ||
  process.env.EXPO_PUBLIC_THIRDWEB_CLIENT_ID ||
  process.env.PRYV_MOBILE_THIRDWEB_CLIENT_ID ||
  '';

if (!webClientId || !mobileClientId) {
  console.error(
    JSON.stringify({
      ok: false,
      error:
        'Both the web and mobile thirdweb clientId values are required. Pass them as CLI args or set NEXT_PUBLIC_THIRDWEB_CLIENT_ID and EXPO_PUBLIC_THIRDWEB_CLIENT_ID.',
    }),
  );
  process.exit(1);
}

if (webClientId !== mobileClientId) {
  console.error(
    JSON.stringify({
      ok: false,
      error:
        'Web and mobile thirdweb clientId values do not match. Encrypted chat requires both clients to use the same thirdweb in-app wallet project.',
      webClientId,
      mobileClientId,
    }),
  );
  process.exit(1);
}

console.log(
  JSON.stringify({
    ok: true,
    webClientId,
    mobileClientId,
  }),
);
