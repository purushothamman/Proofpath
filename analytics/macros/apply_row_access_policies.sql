{% macro apply_row_access_policies(relation) -%}
  {# Row access policies for Looker Studio are activated in Phase 4/5. #}
  {% if var('enable_row_access_policies', false) %}
    {{ log("Row access policy hook deferred to Phase 4/5 for " ~ relation, info=True) }}
  {% endif %}
{%- endmacro %}
