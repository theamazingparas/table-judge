# Paid: every eval run calls the real models. See evals/README.md.
.PHONY: eval
eval:
	uv run --with deepeval==4.3.7 --with pytest-html==4.2.0 deepeval test run evals -i -n 8 --dist loadgroup \
		--html=evals/reports/report-$$(date +%F-%H%M).html --self-contained-html
