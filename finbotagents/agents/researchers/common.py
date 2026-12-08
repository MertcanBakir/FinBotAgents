"""Shared researcher prompts and debate presentation."""
from finbotagents.agents.context import (
    get_instrument_context_from_state,
    get_language_instruction,
    report_or_absent,
)
from finbotagents.dataflows.config import get_config


def create_researcher(llm, side, phase):
    if side not in ('bull', 'bear') or phase not in ('initial', 'response', 'update'):
        raise ValueError('Invalid researcher role or phase')
    opponent = 'bear' if side == 'bull' else 'bull'

    def node(state):
        debate = state['investment_debate_state']
        own = debate.get(f'{side}_initial', '')
        opposing = debate.get(f'{opponent}_initial', '')
        if phase == 'initial':
            task = 'Write an independent initial thesis with General view, Arguments, and Limitations. Use at most three decision-relevant arguments; be concise.'
        elif phase == 'response':
            if not own or not opposing:
                raise ValueError('Missing initial thesis')
            previous = debate.get('rounds', [])
            prior = previous[-1] if previous else None
            own_view = prior[f'{side}_update'] if prior else own
            history = '\n'.join(
                f"Round {number}: your objection: {item[f'{side}_response']}\n"
                f"Opponent's reply: {item[f'{opponent}_update']}"
                for number, item in enumerate(previous, 1)
            ) or '(No previous objections.)'
            task = f'''Your initial thesis: {own}
Your latest view: {own_view}
Opposing initial thesis: {opposing}
Your earlier objections and the opponent's replies:
{history}
Briefly identify the specific opposing claim accurately, then respond to that same claim with evidence. Address one or two consequential points in at most 150 words. In later rounds, prioritize a decision-relevant claim from the opposing initial thesis that your earlier objections did not address. If no such claim exists, advance a material unresolved point from the earlier exchange. If neither is supported by evidence, briefly state that there is no additional important objection. Do not distort the opposing view, rephrase an earlier objection as a new one, or invent evidence.'''
        else:
            critique = debate.get(f'{opponent}_response', '')
            if not own or not critique:
                raise ValueError('Missing thesis or opponent response')
            previous = debate.get('rounds', [])
            latest = previous[-1][f'{side}_update'] if previous else own
            task = f'Your initial thesis: {own}\nYour latest view: {latest}\nOpposing response: {critique}\nIdentify the specific challenged reasoning and state what changed in your reasoning and why, in at most 80 words. If nothing changed, say which reasoning remains and why; do not invent a change.'
        reports = ''
        if phase != 'update':
            reports = '\n'.join(f'{name}: {report_or_absent(state.get(name + "_report"), name)}' for name in ('market', 'macro', 'news', 'fundamentals'))
        prompt = f'''You are the {side.title()} researcher. Develop the {"positive" if side == "bull" else "negative"} investment case. {task}
Analysis horizon: {state.get('analysis_horizon', 'unspecified')}
{get_instrument_context_from_state(state)}
{reports}
For each material argument identify its evidence and explain the interpretation. When the evidence date or reporting period is provided, mention it briefly in the same sentence (for example, "in the latest quarterly report" or "according to the March 12 news report"). If the date or period is unknown, say so when relevant; never invent or infer it. Keep references concise and do not add a separate sources list, citation section, or extra paragraph. Distinguish observed evidence, missing or unavailable data, and hypothetical risks or opportunities. Missing evidence is not evidence of a decline or of an increase. State limitations; never invent facts. Do not assign scores, ratings or transaction proposals. Do not add a title or repeat the analysis date.
''' + get_language_instruction()
        response = llm.invoke(prompt)
        if not isinstance(response.content, str) or not response.content.strip():
            raise ValueError('Researcher returned an empty response')
        return {f'{side}_{phase}': response.content.strip()}
    return node


def render_debate(debate):
    d = dict(debate)
    language = str(get_config().get('output_language', 'English')).lower()
    labels = (('İlk tez', "Bear'ın itirazı", "Bull'un görüşündeki değişiklik", "Bull'un itirazı", "Bear'ın görüşündeki değişiklik") if language in ('tr', 'turkish', 'türkçe') else ('Initial thesis', "Bear's response", "Bull's update", "Bull's response", "Bear's update"))
    rounds = d.get('rounds') or [{key: d[key] for key in ('bull_response', 'bear_response', 'bull_update', 'bear_update')}]
    for side, opponent, response_label, update_label in (('bull', 'bear', labels[1], labels[2]), ('bear', 'bull', labels[3], labels[4])):
        parts = [f"### {labels[0]}\n\n{d[f'{side}_initial']}"]
        for number, item in enumerate(rounds, 1):
            parts.append(f"### {number}. {response_label}\n\n{item[f'{opponent}_response']}")
            parts.append(f"### {number}. {update_label}\n\n{item[f'{side}_update']}")
        d[f'{side}_history'] = '\n\n'.join(parts)
    d['history'] = d['bull_history'] + '\n\n' + d['bear_history']
    d['count'] = 2 + 4 * len(rounds)
    return d
