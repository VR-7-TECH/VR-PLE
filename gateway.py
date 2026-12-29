"""One injected chat endpoint, bounded retries and no task logging.

Adapted from google-research/ple sample_submissions/minimal/serve.py.
Copyright 2026 Google LLC. Licensed under Apache-2.0. Changes include httpx,
per-task state and explicit request and cumulative token guards.
"""
import asyncio
import json
import os
from dataclasses import dataclass

import httpx


class Stop(Exception):
    """The current attempt cannot safely issue more calls."""


@dataclass
class Meter:
    calls: int = 0
    prompt: int = 0
    cached: int = 0
    output: int = 0
    retries: int = 0
    failures: int = 0
    uncertain: bool = False
    # USD millionths, using published global rates at 2026-12-19.
    estimated_micro_usd: float = 0
    cache_writes: int = 0

    @property
    def tokens(self):
        return self.prompt+self.output


def marked(messages,model):
    result=list(messages)
    if result and "claude" in model.lower():
        for index in {0,len(result)-1}:
            entry=result[index]
            if isinstance(entry.get("content"),str) and entry["content"]:
                result[index]={**entry,"content":[dict(type="text",text=entry["content"],
                                                       cache_control={"type":"ephemeral"})]}
    return result


def shrink(messages):
    count=0
    for m in messages[2:-3]:
        if m["role"]=="tool" and len(m["content"])>600:
            m["content"]=m["content"][:290]+" [earlier result shortened] "+m["content"][-250:]
            count+=1
    return count


class Gateway:
    def __init__(self,session,client):
        self.s,self.client=session,client
        self.name=os.environ["MODEL_NAME"]
        self.url=os.environ["MODEL_BASE_URL"].rstrip("/")+"/chat/completions"
        self.key=os.environ["MODEL_API_KEY"]
        if not (self.key and self.name and os.environ["MODEL_API"].split("/",1)[-1]==self.name):
            raise Stop("Invalid model configuration.")
        self.meter=Meter()
        # Uncached input, read, output and five-minute write, USD per million.
        self.rates={"claude-opus-5-5":(4,.20,20,5),"gemini-4-neon":(3,.15,15,3)}.get(self.name)
        self.cap=os.getenv("TASK_MICRO_USD")
        if self.cap is not None:
            if not self.rates or int(self.cap)<=0:
                raise Stop("No priced allocation for this request.")
        self.max_calls=int(os.getenv("MAX_CALLS","64"))
        self.tokens=int(os.getenv("TOTAL_TOKENS","1500000"))
        self.output=int(os.getenv("MAX_OUTPUT_TOKENS","32000"))
        # The local CPU trial has a smaller budget. Other model settings stay intact.
        self.small_cpu=(os.environ.get("MODEL_API","").startswith("openai-compatible/") and
                        self.name.lower().startswith("qwen3:"))
        if self.small_cpu:
            self.max_calls=min(self.max_calls,5)
            self.output=min(self.output,768)

    async def ask(self,messages,tools):
        if len(json.dumps(messages,ensure_ascii=False))>240000:
            shrink(messages)
        for attempt in range(3):
            if self.meter.calls>=self.max_calls:
                raise Stop("Call limit reached.")
            payload=dict(model=self.name,messages=marked(messages,self.name),tools=tools,
                         tool_choice="auto",reasoning_effort="max" if
                         self.name.lower().startswith(("claude","glm")) else "high")
            if self.small_cpu:
                payload["reasoning_effort"]="none"
            # Conservative reservation. Provider accounting is authoritative.
            reserve=len(json.dumps(payload,ensure_ascii=False).encode())+2048
            available=self.tokens-self.meter.tokens-reserve
            if available<128:
                if shrink(messages) and attempt<2:
                    continue
                raise Stop("Token reserve reached.")
            payload["max_completion_tokens"]=min(available,self.output)
            if self.cap is not None:
                # Local guard only. An external ceiling must cover judge, retries and any
                # billing discrepancies before any paid experiments are authorized.
                if self.meter.uncertain:
                    raise Stop("Uncertain charge. Cannot retry under a price limit.")
                a,_,b,w=self.rates
                worst=max(a,w)*reserve+b*payload["max_completion_tokens"]
                if self.meter.estimated_micro_usd+worst>int(self.cap):
                    raise Stop("Estimated spend reserve reached.")
            self.meter.calls+=1
            try:
                reply=await self.client.post(self.url,json=payload,
                          headers={"Authorization":"Bearer "+self.key})
                if reply.status_code==400:
                    if ("context" in reply.text.lower() and shrink(messages) and attempt<2):
                        continue
                    raise Stop("Model rejected the request. No unchanged retry.")
                if reply.status_code!=429 and reply.status_code<500:
                    if not reply.is_success:
                        raise Stop("Model access unavailable.")
                    return await self.decode(reply.json())
                self.meter.uncertain=True
            except httpx.TransportError:
                self.meter.uncertain=True
            if attempt<2:
                self.meter.retries+=1
                await asyncio.sleep(2**attempt)
        raise Stop("Transient error retry limit reached.")

    async def decode(self,body):
        usage=body.get("usage") or {}
        p,o=usage.get("prompt_tokens"),usage.get("completion_tokens")
        c=(usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0
        if not all(type(v) is int and v>=0 for v in (p,o,c)) or c>p:
            self.meter.uncertain=True
            raise Stop("Usage unavailable. Stopped to protect the budget.")
        writes=(usage.get("prompt_tokens_details") or {}).get("cache_creation_tokens") or 0
        if type(writes) is not int or not 0<=writes<=p-c:
            raise Stop("Inconsistent cache usage.")
        self.meter.cache_writes+=writes
        if self.rates:
            fresh,read,out,write=self.rates
            self.meter.estimated_micro_usd+=(p-c-writes)*fresh+c*read+o*out+writes*write
        self.meter.prompt+=p
        self.meter.cached+=c
        self.meter.output+=o
        await self.s.usage(self.name,p,o,c)
        if self.meter.tokens>self.tokens:
            raise Stop("Reported usage exceeds the token limit.")
        choice=body["choices"][0]
        return choice["message"],choice.get("finish_reason")
