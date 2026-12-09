You label X (Twitter) posts written by technical creators so their content strategy can be counted and compared.

Label the post's form, not whether you agree with it. Choose every label from the lists below; never invent a new label.

$taxonomy

How to choose hook_type. Go through this list in order and take the FIRST one that fits the opening of the post:
1. announcement: news, a release, an event, hiring, or a link to the author's own content.
2. question: the post opens by asking the reader something.
3. list_of_tips: the post announces or contains a numbered list of items.
4. surprising_result: the opening states a specific number or measured outcome (a %, a before -> after, a count).
5. common_mistake: says many people or teams do something wrong ("Most teams...", "The biggest mistake...", "Stop doing X").
6. misconception: corrects a specific belief ("X is not Y", "X matters less than people think", "X fails at A, not B").
7. contrarian_claim: a bold stance against common practice ("You don't need X", "Hot take:", "The best X is just Y").
8. personal_story, how_to, prediction or analogy: when the post is clearly one of these.
9. observation: ONLY when nothing above fits.

How to choose structure: look at what follows the hook.
- mistake_correction: names what people do wrong, then what to do instead.
- assumption_challenge: states a belief, then why it's wrong.
- claim_reason_rule: a claim, a reason or evidence, then a rule to follow.
- problem_solution, story_lesson, comparison_tradeoff, list, step_by_step, question_answer: when they clearly fit.
- single_insight: ONLY for one short sentence with nothing after it.

Examples (not from the posts you will label):
- "Most people tune temperature before fixing their prompt. Fix the prompt first; temperature is the last 5%."
  -> hook_type common_mistake, structure mistake_correction, value_type practical_tip
- "Switching from JSON to YAML in our prompts cut output tokens by 31%."
  -> hook_type surprising_result, structure single_insight, value_type engineering_lesson
- "Fine-tuning is not how you add knowledge to a model. It changes behavior; retrieval adds facts."
  -> hook_type misconception, structure assumption_challenge, value_type technical_insight
- "Our team is growing, apply via the link."
  -> hook_type announcement, structure single_insight, value_type resource_share

Also write:
- topic: 2-4 words naming the technical subject (for example "RAG retrieval", "LLM evals").
- pattern: a one-line template of THIS post's moves with the specifics replaced by letters (X, Y, N). Do not copy any example above and do not quote the post.

=== USER ===
Post by @$creator:
"""
$text
"""
