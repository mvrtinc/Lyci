"""HTTP/WebSocket-адаптер для нового Desktop UI.

Пакет не содержит бизнес-логики: только маршруты FastAPI, схемы запросов
и сервис-обёртка, которая вызывает существующие классы Люси
(`LucyAssistant`, `ProactiveBridge`, `MemoryBridge`).
"""
