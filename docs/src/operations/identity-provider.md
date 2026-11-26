# Signing in through an identity provider

People can sign in through an OpenID Connect provider, such as Keycloak, Zitadel, Google Workspace or NeoZen. Passwords keep working. An instance has one provider.

## Setting it up

Register the app at the provider as a confidential web client, with this redirect address:

```
https://stats.example.com/auth/oidc/callback
```

It asks for the scopes `openid` and `email`, with the authorization code and PKCE. Then set the variables, and restart the app:

```
PUBLIC_URL=https://stats.example.com
OIDC_ISSUER=https://login.example.com
OIDC_CLIENT_ID=…
OIDC_CLIENT_SECRET=…
OIDC_NAME=Example login
OIDC_ALLOWED_DOMAINS=example.com
```

On Hop3, the secret goes through `hop3 env set --app abilian-analytics OIDC_CLIENT_SECRET=…`, never in `hop3.toml`. `OIDC_ISSUER` is the `issuer` of the provider's `/.well-known/openid-configuration`, to the last slash. The [configuration reference](../reference/configuration.md) lists every variable.

The sign-in page then offers **Sign in with Example login** above the password form.

## Whose account it opens

1. An account already linked to that person at the provider. The provider's own identifier is what counts: their email may change.
2. Otherwise, the account with their email, or a new one without a password, which is then linked. The address must be under one of `OIDC_ALLOWED_DOMAINS`, and verified by the provider. Everyone else is refused, and told why.

An email never opens an administrator's or a staff account: whoever runs the provider could otherwise become an administrator. They sign in with their password once, and link their identity on their account page. Anyone with a password can do the same, whatever their address at the provider.

Making someone an administrator afterwards keeps their link: the provider then opens an administrator's account.

An address given to someone else at the provider doesn't open the former holder's account, which stays linked to the former holder. Deactivate that account, under **Administration → Users**. Create one under another address for the new holder, who links their identity to it on its account page.

## Closing an account

Removing someone at the provider stops their next sign-in, and a session already open lasts until it expires (`AUTH_SESSION_TIMEOUT`, a day by default). To close the account at once, deactivate it under **Administration → Users**: its sessions end, its API token and its password stop working.

## When it fails

**Signing in with … didn't work** is all the person sees. The log says why, `WARNING sign-in with … failed:`, for instance a provider that can't be reached, an issuer that isn't the one its discovery document names, or a wrong client secret. People with a password, administrators among them, can still sign in.

Changing `OIDC_ISSUER` starts over: identities linked at the former provider open nothing at the new one. Accounts with a verified address under the allowed domains are linked again at their next sign-in, administrators link theirs from their account page.
