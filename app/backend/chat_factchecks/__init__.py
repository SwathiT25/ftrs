"""Fact-check cards for chat answers, saved with the conversation they belong to.

The Fake News & Propaganda module checks a chat answer claim by claim and shows a card under it. This package keeps the finished
card per person, conversation and answer, in the same Postgres database as the chat history, so reopening a conversation from
History shows the cards again and deleting the conversation removes them. One table serves every chat mode (unified, News, Social):
their session ids are unique, so (owner, session) is enough.

The table (migrations/001_chat_factchecks.sql) is created on first use by store.py; no manual migration step.
"""
