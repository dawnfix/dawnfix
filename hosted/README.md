# hosted/

Only for Dawnfix Enterprise, the hosted part (status page, digest and alert emails, the Fleet
board). Everything else in this repo runs without it.

`service.sh` talks to the hosted service with your Enterprise key. Run it in your own
terminal, so the key never passes through a coding agent or a chat. The key comes from
`$DAWNFIX_ENTERPRISE_KEY`, or the script asks for it without echo.

```sh
hosted/service.sh license                                  # what the key covers
hosted/service.sh workspace --emails a@example.com         # status page sign-in and digest recipients
hosted/service.sh client --name "Client Co" --emails it@client.example --repo owner/name
                                                           # a client workspace; its key goes straight
                                                           # into that repo's DAWNFIX_ENTERPRISE_KEY secret
hosted/service.sh fleet-client --name "Client Co" [--emails ...] [--weekly on|off] [--auto-send on|off]
                                                           # a client on the Fleet board
```

Two kinds of key. The one in CI (`DAWNFIX_ENTERPRISE_KEY`) only reports and reads `license`.
`workspace`, `client` and `fleet-client` change who signs in and gets mail, names and client
workspaces, so they need an **admin key**: ask for one, use it only here, and never store it in
CI. A newly added address gets one email asking it to confirm, and receives no digest, alert
or report until it does (or signs in); the members already confirmed are told of every change.

`DAWNFIX_URL` overrides the service URL (default `https://dawnfix.dev`, https only). The
answers are JSON and never hold a key.

To get an Enterprise key, see https://dawnfix.dev/pricing.
