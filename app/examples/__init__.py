"""Lily's real replies as style examples (RAG): customer message → how Lily answered.

For each new customer message the bot is shown the most similar past messages and Lily's real
answers, so it copies her wording, length and tone. Facts and prices never come from here:
they stay in knowledge.md and the tools. Sources: WhatsApp chat exports (chat_import.py) and
drafts the owner edited before sending (the bot learns from her corrections).
"""
