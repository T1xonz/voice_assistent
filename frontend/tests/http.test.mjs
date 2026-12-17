import assert from "node:assert/strict";
import { test } from "node:test";
import { fetchJson, UnauthorizedError } from "../src/http.ts";

test("request deadline aborts a stalled fetch", async (t) => {
  let signal;
  t.mock.method(globalThis,"fetch",async (_url,options)=> {
    signal=options.signal;
    return await new Promise((_resolve,reject)=>signal.addEventListener("abort",()=>reject(new DOMException("aborted","AbortError"))));
  });
  await assert.rejects(fetchJson("/test",{},"failed",10),/не ответил вовремя/);
  assert.equal(signal.aborted,true);
});
test("deadline also covers reading the response body", async (t) => {
  t.mock.method(globalThis,"fetch",async (_url,options)=>({status:200,ok:true,
    json:()=>new Promise((_resolve,reject)=>options.signal.addEventListener("abort",()=>reject(new DOMException("aborted","AbortError")))),
  }));
  await assert.rejects(fetchJson("/test",{},"failed",10),/не ответил вовремя/);
});
test("parent cancellation aborts obsolete reads and is not misreported as a timeout", async (t) => {
  t.mock.method(globalThis,"fetch",async (_url,options)=>new Promise((_resolve,reject)=> {
    options.signal.addEventListener("abort",()=>reject(new DOMException("aborted","AbortError")));
  }));
  const controller=new AbortController();
  const pending=fetchJson("/test",{signal:controller.signal},"failed",1000);
  controller.abort();
  await assert.rejects(pending,{name:"AbortError"});
});
test("expired Telegram authentication is distinguished from an infrastructure error", async (t) => {
  t.mock.method(globalThis,"fetch",async ()=>new Response("unauthorized",{status:401}));
  await assert.rejects(fetchJson("/test",{},"failed"),UnauthorizedError);
});
