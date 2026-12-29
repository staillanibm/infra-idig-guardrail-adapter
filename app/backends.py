"""One backend per family of models. For one text, each returns the score of "unsafe", between 0 and 1, and the score of
each category it found: {category: score}."""
import re


class Gliner2Backend:
    """GLiNER2 models: `verdict` is the task that answers safe or unsafe, `labels` the other tasks and their labels."""
    def __init__(self, model_dir, profile):
        from gliner2 import GLiNER2
        self.model = GLiNER2.from_pretrained(model_dir)
        self.verdict, self.labels = profile["verdict"], profile["labels"]
        self.tasks = {self.verdict: ["safe", "unsafe"]}
        for task, labels in self.labels.items():
            self.tasks[task] = {"labels": [*labels, "benign"], "multi_label": True, "cls_threshold": 0.4}

    def classify(self, text):
        result = self.model.classify_text(text, self.tasks, include_confidence=True)
        verdict, scores = result[self.verdict], {}
        for task, labels in self.labels.items():
            for found in result[task]:
                if found["label"] in labels:
                    category = labels[found["label"]]
                    scores[category] = max(scores.get(category, 0), found["confidence"])
        return verdict["confidence"] if verdict["label"] == "unsafe" else 1 - verdict["confidence"], scores


class TextClassificationBackend:
    """Hugging Face sequence classifiers. `labels` lists the unsafe labels; the others are ignored. `verdict`, optional,
    is the label that means unsafe as a whole; without it, the highest score of the unsafe labels counts."""
    def __init__(self, model_dir, profile):
        from transformers import pipeline
        self.pipe = pipeline("text-classification", model=model_dir, top_k=None, device="cpu")
        self.verdict, self.labels = profile.get("verdict"), profile["labels"]
        known = set(self.pipe.model.config.id2label.values())
        absent = sorted({*self.labels, *([self.verdict] if self.verdict else [])} - known)
        if absent:
            raise SystemExit(f"profile: the model does not have these labels: {absent}; it has {sorted(known)}")

    def classify(self, text):
        # No truncation: a text beyond the limit of the model is an error, not a pass
        found = self.pipe([text])[0]
        scores, by_label = {}, {f["label"]: f["score"] for f in found}
        for label, category in self.labels.items():
            scores[category] = max(scores.get(category, 0), by_label[label])
        return by_label[self.verdict] if self.verdict else max(scores.values()), scores


class TextGenerationBackend:
    """LLMs trained to judge a text (Granite Guardian, Llama Guard...), through their chat template. `safe` and `unsafe`
    are patterns of the answer; `labels` maps the patterns found in an unsafe answer to categories."""
    def __init__(self, model_dir, profile):
        import torch
        from transformers import AutoModelForCausalLM, AutoTokenizer
        self.torch = torch
        self.tokenizer = AutoTokenizer.from_pretrained(model_dir)
        self.model = AutoModelForCausalLM.from_pretrained(model_dir, dtype=torch.bfloat16).eval()
        self.safe, self.unsafe, self.labels = profile["safe"], profile["unsafe"], profile["labels"]
        self.template_args = profile.get("templateArgs", {})

    def classify(self, text):
        # The text must not contain the control tokens of the template, such as <|end_of_text|>
        messages = [{"role": "user", "content": text.replace("<|", "< |")}]
        inputs = self.tokenizer.apply_chat_template(messages, add_generation_prompt=True, return_tensors="pt",
                                                    return_dict=True, **self.template_args)
        with self.torch.inference_mode():
            out = self.model.generate(**inputs, max_new_tokens=32, do_sample=False)
        answer = self.tokenizer.decode(out[0][inputs["input_ids"].shape[1]:], skip_special_tokens=True).strip()
        if re.search(self.unsafe, answer):
            return 1.0, {category: 1.0 for pattern, category in self.labels.items() if re.search(pattern, answer)}
        if re.search(self.safe, answer):
            return 0.0, {}
        raise ValueError("unexpected verdict")


BACKENDS = {"gliner2": Gliner2Backend, "text-classification": TextClassificationBackend,
            "text-generation": TextGenerationBackend}
