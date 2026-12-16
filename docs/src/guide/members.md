# Members

Your team works on all your organization's projects, each with the role they need: viewers read the reports, editors set the projects up, owners also manage the members.

Your projects belong to your **organization**: one is made with your account. The pages leave it unnamed while it is the only one you belong to. **Members**, in the menu, lists who belongs to it. Invite a colleague there to work on all its projects with you. To show a client one project alone, see [giving someone access](sharing.md#giving-someone-access).

![Who sees what: the organization's owners, editors and viewers reach all its projects; someone given access to one project, and anyone with a share link, see that project's report and nothing else](../images/diagrams/who-sees-what.svg)

## Roles

| Role | Reads the reports | Creates and sets up projects, shares them | Deletes projects, manages the members |
|---|---|---|---|
| **Viewer** | yes | | |
| **Editor** | yes | yes | |
| **Owner** | yes | yes | yes |

- Setting up a project is everything in its settings, its visit log and excluded traffic, its notes, segments, labels and share links, the people who read it alone, and archiving it. Shortening how long its visits are kept is the owners' alone: it deletes the older ones.
- Alerts, on the bell and by email, go to the owners and editors. Anyone who reads a project can ask for its [email report](reports.md#email-reports).
- An organization keeps an owner: the last one can't leave or step down before making someone else an owner.
- **Administrators** run the instance. They read the projects of the organizations they belong to, and no other.

## Inviting someone

Owners invite, with an email and a role, under **Invite someone**. The page gives a link, once, and sends it on an instance that sends mail. It lets in the account with that address alone, within a week. Someone without an account gets one from an administrator first, or by signing in through the [identity provider](../operations/identity-provider.md), if the instance has one.

![Members: an owner, an editor and a viewer, an invitation pending, and the form to invite someone](../images/screenshots/members.png)

Inviting the same person again makes a new link, which replaces the first. **Withdraw** takes an invitation back. An invitation also lapses when whoever sent it may no longer invite.

Invite someone as a viewer or an editor; once they are a member, the menu next to their name makes them an owner.

## Belonging to several

With your own organization and another's, the menu lists both under **Organizations**, the overview groups the projects by organization, and a new project asks which it goes to. The overview's **Organization** menu shows one organization's projects alone, with their totals and their visits together on one chart. Its owners name it, on its members' page.

**Leave**, in the menu next to your name, closes the organization's projects to you, those shared with you one by one included. Being removed does the same.
