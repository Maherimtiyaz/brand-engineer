Support-bot RAG: moved from top-40 chunks to top-8 with a cross-encoder reranker.
Eval set: 120 real support questions, graded by two engineers.
Accuracy 71% -> 83%. P50 latency 6.1s -> 2.4s. Token cost per answer down ~70%.
Root cause: the long context included old and new versions of the same policy doc, and the model mixed them.
Also tried three different embedding models first: none moved accuracy more than 2 points.
