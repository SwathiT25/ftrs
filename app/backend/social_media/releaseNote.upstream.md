# Social Monitoring Dashboard

# Release Notes – Version 1.0 (Dashboard & Platform Management)

---

## Release Objective

This release introduces the first complete version of the **Social Monitoring Dashboard**.

The primary objective of this release is to validate the functionality and stability of the dashboard and its supporting operational features.

### Scope

The following modules and features are included in this release:

- Dashboard
- Platform Monitoring Pages
- Configuration Management
- Pipeline Monitoring
- Operational Logging
- Statistics & Analytics
- Frontend ↔ Backend Integration
- CRUD Operations for Platform Configuration
- Authentication & Role-Based Access
- Email & In-App Alert Notifications
- Form Validation

> **Note**
>
> This release focuses on validating the dashboard and operational tooling. Validation of the social media scraper pipelines is **outside the scope** of this release.

---

# Platforms Covered

## YouTube

### Features Implemented

- Overview Dashboard
- Pipeline Monitoring
- Keyword Management
- Channel Management
- Logs
- Statistics

---

## LinkedIn

### Features Implemented

- Overview Dashboard
- Pipeline Monitoring
- Keyword Management
- Source Management
- Logs
- Statistics

---

## Snapchat

### Features Implemented

- Overview Dashboard
- Pipeline Monitoring
- Keyword Management
- Logs
- Statistics

---

## Instagram

### Features Implemented

- Overview Dashboard
- Pipeline Monitoring
- Hashtag Management
- Profile Management
- Logs
- Statistics

---

## Facebook

### Features Implemented

- Overview Dashboard
- Pipeline Monitoring
- Keyword Management
- Profile Management
- Logs
- Statistics

---

## Telegram

### Features Implemented

- Overview Dashboard
- Pipeline Monitoring
- Channel Management
- Logs
- Statistics

---

## WhatsApp

### Features Implemented

- Overview Dashboard
- Pipeline Monitoring
- Channel Management
- Logs
- Statistics

---

## Reddit

### Features Implemented

- Overview Dashboard
- Pipeline Monitoring
- Keyword Management
- Hashtag (Subreddit) Management
- Logs
- Statistics

---

## Pinterest

### Features Implemented

- Overview Dashboard
- Pipeline Monitoring
- Keyword Management
- Hashtags (read-only view)
- Logs
- Statistics

> **Note**
>
> X/Twitter is **not** included in this release. Scraper code exists under `social_media/twitter/`, but it has no dashboard integration yet.

---

# Features Included

## 1. Dashboard

The Dashboard serves as the landing page for the Social Monitoring platform.

### Test Checklist

- Dashboard loads successfully
- Navigation works correctly
- Dashboard cards render correctly
- Every platform (YouTube, LinkedIn, Snapchat, Instagram, Facebook, Telegram, WhatsApp, Reddit, Pinterest) is represented in the platform/status summary
- No blank or broken sections
- No browser console errors

---

# Platform Modules

## 1. Overview

### Verify

- Overview page loads successfully
- Pipeline Health section displays correctly
- Status indicators are displayed correctly

---

## 2. Pipeline Monitoring

### Verify

- Pipeline runs are displayed
- Pipeline status is shown correctly (Running / Completed / Failed)
- Sorting functionality works correctly

---

## 3. Keyword Management

### Verify

- Existing keywords are displayed
- Add Keyword
- Edit Keyword
- Delete Keyword
- Search / Filter

### Additionally Verify

- Configuration file is updated after any CRUD operation.
- The Add/Edit form rejects an empty or invalid keyword and shows a validation message instead of submitting.

---

## 4. Channel / Source Management

### YouTube

Verify:

- Existing channels load
- Add Channel
- Edit Channel
- Delete Channel

### LinkedIn

Verify:

- Existing sources load
- Add Source
- Edit Source
- Delete Source

### Telegram / WhatsApp

Verify:

- Existing channels load
- Add Channel
- Edit Channel
- Delete Channel

### Additionally Verify

- Configuration file is updated correctly after changes.
- The Add/Edit form rejects an empty or invalid name/URL and shows a validation message instead of submitting.

---

## 5. Hashtag Management

### Instagram / Reddit

Verify:

- Existing hashtags (or subreddits, for Reddit) load
- Add Hashtag
- Edit Hashtag
- Delete Hashtag
- Enable / Disable toggle updates status immediately

### Additionally Verify

- Configuration file is updated after any CRUD operation.
- The Add/Edit form rejects an empty hashtag and shows a validation message instead of submitting.

---

## 6. Profile Management

### Instagram / Facebook

Verify:

- Existing profiles load
- Add Profile
- Edit Profile
- Delete Profile
- Enable / Disable toggle updates status immediately

### Additionally Verify

- Configuration file is updated after any CRUD operation.
- The Add/Edit form rejects an empty profile (and, for Facebook, an invalid URL) and shows a validation message instead of submitting.

---

## 7. Logs

### Verify

- Logs load successfully
- Filtering works correctly
- Search functionality works
- Log levels are displayed correctly
- The Pipeline filter dropdown lists only that platform's own pipeline(s) — never another platform's

---

## 8. Statistics

### Verify

- Charts render correctly
- Date filters function correctly

---

## 9. Authentication

### Verify

- Login page loads and accepts the bootstrap admin credentials
- An invalid email/password is rejected with a clear error message
- All dashboard routes redirect to the login page when not authenticated
- Session persists across a page refresh
- Logout clears the session and redirects to the login page

### Additionally Verify

- Non-admin users cannot access **Settings → Users** or **Settings → Alerts**
- An admin can create, edit, and deactivate users under **Settings → Users**

---

## 10. Alerts & Notifications

### Verify

- The in-app notification bell shows recent pipeline failures across all platforms
- **Settings → Alerts** lists configured recipient emails
- An admin can add, edit, and remove alert recipient emails
- A pipeline failure triggers an email to active recipients (requires `ALERT_EMAIL_ENABLED=true` and valid SMTP settings)
- The same failure is not emailed twice

---

# Navigation Testing

Verify the following across the application:

- Sidebar navigation
- Every integrated platform expands into its own submenu (Overview / Pipelines / Keywords-or-Hashtags / Logs / Statistics) — not a flat link
- Browser Back button
- Browser Forward button
- Active menu highlighting

---

# UI Testing

Verify the application for:

- Responsive layout
- Proper scrolling behaviour
- Icons displayed correctly
- Dark theme consistency
- No overlapping components

---

# Configuration Testing

Verify that configuration updates persist correctly.

### Test

- Keyword additions
- Keyword modifications
- Keyword deletion
- Channel updates
- LinkedIn source updates
- Hashtag additions/modifications/deletion (Instagram, Reddit)
- Profile additions/modifications/deletion (Instagram, Facebook)

Configuration changes should remain after refreshing the application.

---

# Performance Testing

Verify:

- Dashboard loads within acceptable time
- Large tables remain responsive
- Log pages handle large log files without noticeable lag

---

# Regression Testing

Ensure that changes made in one platform do **not** affect another platform.

### Verify

- Updating LinkedIn keywords should not modify YouTube keywords.
- Editing YouTube channels should not affect LinkedIn sources.
- Statistics pages should display only their respective platform data.
- Logs pages should display only their respective platform's log entries and pipeline options.
- Navigation between platform modules should remain stable.
- Existing functionality should continue to work after configuration updates.
- Adding auth/alerts to newer platforms should not change behavior for YouTube, LinkedIn, or Snapchat.

---

# Expected Test Deliverables

Please report the following for any issues encountered:

- Functional defects
- UI / UX inconsistencies
- Performance issues
- Browser console errors
- Browser compatibility issues
- Steps to reproduce the issue
- Screenshots and/or screen recordings where applicable

---

# Known Scope & Limitations

The following items are **outside the scope** of this release:

- Production scraper pipeline validation
- X/Twitter dashboard integration (scraper code only)
- CI/CD deployment pipeline / Docker-based production deployment
- Automated test suite (this release is validated manually against the checklists above)

Additionally,

- Configuration changes affect the local development configuration included with the application.
- Configuration changes are **not intended** to modify production server configurations.

---

# Overall Testing Goal

The objective of this testing cycle is to verify that the **Social Monitoring Dashboard** is stable, functional, and ready for operational use.

Testing should focus on validating:

- Feature completeness
- CRUD operations
- Navigation
- UI consistency
- Frontend ↔ Backend integration
- Configuration management
- Logging
- Statistics
- Authentication & role-based access
- Alerts & notifications
- Platform-specific functionality
- Overall application stability

Any defects should be reported with sufficient detail to allow developers to reproduce and resolve the issue efficiently.
