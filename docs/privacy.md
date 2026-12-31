# Clipper privacy policy

Clipper is a personal automation tool used only by its owner to upload videos to the owner's own YouTube channels and Instagram accounts. It is not a public service and does not collect data from any other person.

## What the app accesses
- It requests the YouTube scope `https://www.googleapis.com/auth/youtube.upload`, which only allows uploading videos to the channel the owner selects at sign-in.
- It cannot read, edit or delete existing videos, and it cannot read account or analytics data.

## How data is used and stored
- Instagram and YouTube credentials are stored in PostgreSQL runtime credential state and are used only to publish the owner's videos.
- API secrets are supplied to production through AWS Systems Manager Parameter Store.
- No Google user data is collected, sold, shared, transferred to third parties, or used for advertising.
- Clipper's use of information received from Google APIs adheres to the [Google API Services User Data Policy](https://developers.google.com/terms/api-services-user-data-policy), including the Limited Use requirements.

## Revoking access
Access can be revoked at any time at https://myaccount.google.com/permissions. Stored credentials can then be removed from PostgreSQL.

## Contact
Questions can be raised as an issue at https://github.com/Nicholas1771/Clipper/issues.
