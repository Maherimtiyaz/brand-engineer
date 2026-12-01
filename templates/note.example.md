Example note (files starting with "_" are ignored; copy this to a new file like 2026-11-26.md).

Write notes in whatever form is fastest. What makes a good note:
- something you built, debugged, measured or got wrong
- a real number (latency, accuracy, cost, chunk count)
- what you expected vs what happened

Example:
Moved our support-bot RAG from top-40 chunks to top-8 with a reranker.
Answer accuracy on our 120-question eval set went 71% -> 83%.
Latency dropped from 6.1s to 2.4s. The bigger context had been adding contradicting chunks.
