{% macro normalize_skill(s) -%}
  regexp_replace(trim(lower({{ s }})), r'\s+', ' ')
{%- endmacro %}
